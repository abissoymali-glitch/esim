from flask import Flask, jsonify, Response
import requests
import time
import json
import os
from datetime import datetime, timedelta, timezone
from threading import Lock, Thread
from collections import defaultdict

app = Flask(__name__)
app.json.ensure_ascii = False

API_URL = "https://esim-sms.com/api/messages/cdr"
API_TOKEN = "AGT-Aap2ftnfmbkAwDL6SdMZPvj9IRyV1y2N"
PAGE_SIZE = 500

CONTAINER_URL = "http://194.238.28.236:8000/container"
NUMPANEL_URL = "https://numberpanel.tech/api/otp?count=2"
CONTAINER_LIMIT = 2
ESIM_CACHE_FILE = "esim_cache.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}

# ---------- DDoS / RATE LIMIT ----------
RATE_LIMIT_MAX = 30
RATE_LIMIT_WINDOW = 60
rate_buckets = defaultdict(list)
rate_lock = Lock()

def is_rate_limited(ip):
    now = time.time()
    with rate_lock:
        bucket = rate_buckets[ip]
        bucket[:] = [t for t in bucket if now - t < RATE_LIMIT_WINDOW]
        if len(bucket) >= RATE_LIMIT_MAX:
            return True
        bucket.append(now)
        return False

@app.before_request
def rate_limit_hook():
    ip = request.headers.get("X-Forwarded-For", "?").split(",")[0].strip()
    if is_rate_limited(ip):
        return jsonify({"error": "rate limit exceeded"}), 429

# ---------- STATE ----------
state_lock = Lock()
cache = {"otps": [], "last_time": None, "updated": None, "sources": {}}

def load_esim_cache():
    try:
        with open(ESIM_CACHE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []

def save_esim_cache(rows):
    try:
        with open(ESIM_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False)
    except Exception:
        pass

last_good_esim = load_esim_cache()

def normalize(row):
    num = row.get("number") or row.get("phone") or ""
    return {
        "number": num,
        "message": row.get("message") or row.get("text") or row.get("sms") or "",
        "otp_id": row.get("otp_id") or row.get("id") or f'{num}{int(time.time() * 1000)}',
        "cli": row.get("cli") or row.get("service") or row.get("app") or "",
        "time": row.get("time") or row.get("created_at") or row.get("date") or "",
    }

def fetch_esim():
    global last_good_esim
    start_date = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        r = requests.get(
            API_URL,
            headers={**HEADERS, "X-API-Token": API_TOKEN},
            params={"startDate": start_date, "pageSize": PAGE_SIZE},
            timeout=5,
        )
        if r.status_code == 400:
            return list(last_good_esim)
        r.raise_for_status()
        data = r.json()
        rows = data if isinstance(data, list) else data.get("data") or []
        if rows:
            last_good_esim = rows
            save_esim_cache(rows)
        return list(last_good_esim)
    except Exception:
        return list(last_good_esim)

def fetch_container():
    try:
        r = requests.get(CONTAINER_URL, headers=HEADERS, timeout=5)
        r.raise_for_status()
        data = r.json()
        rows = data if isinstance(data, list) else (data.get("messages") or data.get("otps") or data.get("data") or [])
        rows = sorted(rows, key=lambda x: x.get("time") or x.get("created_at") or x.get("date") or "", reverse=True)
        return [normalize(x) for x in rows[:CONTAINER_LIMIT]]
    except Exception:
        return []

def fetch_numberpanel():
    try:
        r = requests.get(NUMPANEL_URL, headers=HEADERS, timeout=5)
        r.raise_for_status()
        data = r.json()
        rows = data if isinstance(data, list) else (data.get("otps") or data.get("messages") or data.get("data") or [])
        return [normalize(x) for x in rows]
    except Exception:
        return []

def refresh_cache():
    results = {"esim": [], "container": [], "numberpanel": []}
    res_lock = Lock()

    def worker(name, fn):
        try:
            data = fn()
            with res_lock:
                results[name] = data
        except Exception:
            pass

    threads = [
        Thread(target=worker, args=("esim", lambda: [normalize(x) for x in fetch_esim()])),
        Thread(target=worker, args=("container", fetch_container)),
        Thread(target=worker, args=("numberpanel", fetch_numberpanel)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=8)

    all_raw = results["esim"] + results["container"] + results["numberpanel"]
    seen = set()
    deduped = []
    for o in all_raw:
        k = (o["number"], o["message"], o["time"])
        if k not in seen:
            seen.add(k)
            deduped.append(o)
    deduped.sort(key=lambda x: x.get("time") or "", reverse=True)

    with state_lock:
        cache["otps"] = deduped
        cache["last_time"] = deduped[0]["time"] if deduped else None
        cache["updated"] = time.time()
        cache["sources"] = {k: len(v) for k, v in results.items()}

def background_loop():
    while True:
        try:
            refresh_cache()
        except Exception:
            pass
        time.sleep(5)

refresh_cache()
Thread(target=background_loop, daemon=True).start()

@app.route("/")
def index():
    return jsonify({"status": "ok", "endpoint": "/messages"})

@app.route("/messages", methods=["GET"])
def get_messages():
    with state_lock:
        age = round(time.time() - cache["updated"], 1) if cache["updated"] else None
        payload = {
            "meta": {"code": 200, "status": "ok"},
            "data": {
                "cached": True,
                "cache_age": age,
                "sources": cache["sources"],
                "otps": cache["otps"],
            },
            "last_time": cache["last_time"],
        }
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    return Response(body, status=200, content_type="application/json; charset=utf-8")

@app.route("/debug")
def debug():
    out = {}
    out["esim"] = fetch_esim()[:3]
    out["container"] = fetch_container()
    out["numberpanel"] = fetch_numberpanel()
    return jsonify(out)

@app.route("/health")
def health():
    return jsonify({"status": "ok"})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, threaded=True)
