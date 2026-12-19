from flask import Flask, jsonify, Response, request
import requests
import time
import json
import os
import traceback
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

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}

# ---------- DDoS / RATE LIMIT ----------
RATE_LIMIT_MAX = 60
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
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "?").split(",")[0].strip()
    if ip in ("127.0.0.1", "localhost", "?"):
        return
    if is_rate_limited(ip):
        return jsonify({"error": "rate limit exceeded"}), 429

# ---------- STATE ----------
state_lock = Lock()
cache = {"otps": [], "last_time": None, "updated": None, "sources": {}}
last_good_esim = []

def normalize(row):
    try:
        if not isinstance(row, dict):
            return None
        num = row.get("number") or row.get("phone") or ""
        return {
            "number": str(num),
            "message": str(row.get("message") or row.get("text") or row.get("sms") or ""),
            "otp_id": str(row.get("otp_id") or row.get("id") or f'{num}{int(time.time() * 1000)}'),
            "cli": str(row.get("cli") or row.get("service") or row.get("app") or ""),
            "time": str(row.get("time") or row.get("created_at") or row.get("date") or ""),
        }
    except Exception:
        return None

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
        rows = data if isinstance(data, list) else (data.get("data") if isinstance(data, dict) else [])
        if not isinstance(rows, list):
            rows = []
        if rows:
            last_good_esim = rows
        return list(last_good_esim)
    except Exception:
        return list(last_good_esim)

def fetch_container():
    try:
        r = requests.get(CONTAINER_URL, headers=HEADERS, timeout=5)
        r.raise_for_status()
        data = r.json()
        rows = data if isinstance(data, list) else (data.get("messages") or data.get("otps") or data.get("data") or [])
        if not isinstance(rows, list):
            rows = []
        rows = sorted(rows, key=lambda x: x.get("time") or x.get("created_at") or x.get("date") or "", reverse=True)
        out = [normalize(x) for x in rows[:CONTAINER_LIMIT]]
        return [x for x in out if x]
    except Exception:
        return []

def fetch_numberpanel():
    try:
        r = requests.get(NUMPANEL_URL, headers=HEADERS, timeout=5)
        r.raise_for_status()
        data = r.json()
        rows = data if isinstance(data, list) else (data.get("otps") or data.get("messages") or data.get("data") or [])
        if not isinstance(rows, list):
            rows = []
        out = [normalize(x) for x in rows]
        return [x for x in out if x]
    except Exception:
        return []

def refresh_cache():
    results = {"esim": [], "container": [], "numberpanel": []}
    res_lock = Lock()
    errors = {}

    def worker(name, fn):
        try:
            data = fn()
            with res_lock:
                results[name] = data if isinstance(data, list) else []
        except Exception as e:
            with res_lock:
                errors[name] = str(e)
                results[name] = []

    def run_esim():
        return [x for x in (normalize(y) for y in fetch_esim()) if x]

    threads = [
        Thread(target=worker, args=("esim", run_esim)),
        Thread(target=worker, args=("container", fetch_container)),
        Thread(target=worker, args=("numberpanel", fetch_numberpanel)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=6)

    all_raw = results["esim"] + results["container"] + results["numberpanel"]
    seen = set()
    deduped = []
    for o in all_raw:
        if not o:
            continue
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
        if errors:
            cache["sources"]["errors"] = errors

def background_loop():
    while True:
        try:
            refresh_cache()
        except Exception:
            traceback.print_exc()
        time.sleep(5)

Thread(target=background_loop, daemon=True).start()

@app.route("/")
def index():
    return jsonify({"status": "ok", "endpoint": "/messages"})

@app.route("/messages", methods=["GET"])
def get_messages():
    with state_lock:
        empty = not cache["otps"] or cache["updated"] is None

    if empty:
        # Cache boşsa anında zorla doldur
        try:
            refresh_cache()
        except Exception:
            traceback.print_exc()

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
    for name, url, extra_headers, params in [
        ("esim", API_URL, {"X-API-Token": API_TOKEN}, {
            "startDate": (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "pageSize": PAGE_SIZE,
        }),
        ("container", CONTAINER_URL, {}, None),
        ("numberpanel", NUMPANEL_URL, {}, None),
    ]:
        try:
            r = requests.get(url, headers={**HEADERS, **extra_headers}, params=params, timeout=6)
            try:
                body = r.json()
            except Exception:
                body = r.text[:300]
            out[name] = {"status": r.status_code, "body": body}
        except Exception as e:
            out[name] = {"error": str(e)}
    return Response(json.dumps(out, ensure_ascii=False, indent=2, default=str).encode("utf-8"),
                    status=200, content_type="application/json; charset=utf-8")

@app.route("/health")
def health():
    return jsonify({"status": "ok"})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), threaded=True)
