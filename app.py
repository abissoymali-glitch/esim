from flask import Flask, jsonify, request, Response
import requests
import time
import json
from datetime import datetime, timedelta, timezone
from threading import Lock, Thread
import os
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
    "Accept-Language": "en-US,en;q=0.9,tr;q=0.8",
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

def cleanup_rate_buckets():
    now = time.time()
    with rate_lock:
        dead = [ip for ip, b in rate_buckets.items() if not b or now - b[-1] > RATE_LIMIT_WINDOW * 2]
        for ip in dead:
            del rate_buckets[ip]

@app.before_request
def rate_limit_hook():
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "unknown").split(",")[0].strip()
    if is_rate_limited(ip):
        return jsonify({"error": "rate limit exceeded"}), 429
    if len(rate_buckets) > 10000:
        cleanup_rate_buckets()

# ---------- STATE ----------
lock = Lock()
last_good_esim = []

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
    for _ in range(2):
        try:
            r = requests.get(
                API_URL,
                headers={**HEADERS, "X-API-Token": API_TOKEN, "Origin": "https://esim-sms.com", "Referer": "https://esim-sms.com/"},
                params={"startDate": start_date, "pageSize": PAGE_SIZE},
                timeout=10,
            )
            if r.status_code == 429:
                time.sleep(2)
                continue
            if r.status_code == 400:
                return last_good_esim
            r.raise_for_status()
            data = r.json()
            rows = data if isinstance(data, list) else data.get("data") or []
            if rows:
                last_good_esim = rows
                return rows
            return last_good_esim
        except requests.RequestException:
            time.sleep(0.5)
    return last_good_esim

def fetch_container():
    try:
        r = requests.get(CONTAINER_URL, headers=HEADERS, timeout=10)
        r.raise_for_status()
        data = r.json()
        rows = data if isinstance(data, list) else (data.get("messages") or data.get("otps") or data.get("data") or [])
        rows = sorted(rows, key=lambda x: x.get("time") or x.get("created_at") or x.get("date") or "", reverse=True)
        return [normalize(x) for x in rows[:CONTAINER_LIMIT]]
    except Exception:
        return []

def fetch_numberpanel():
    try:
        r = requests.get(
            NUMPANEL_URL,
            headers={**HEADERS, "Origin": "https://numberpanel.tech", "Referer": "https://numberpanel.tech/"},
            timeout=10,
        )
        r.raise_for_status()
        data = r.json()
        rows = data if isinstance(data, list) else (data.get("otps") or data.get("messages") or data.get("data") or [])
        return [normalize(x) for x in rows]
    except Exception:
        return []

def dedupe(otps):
    seen = set()
    out = []
    for o in otps:
        k = (o["number"], o["message"], o["time"])
        if k not in seen:
            seen.add(k)
            out.append(o)
    return out

@app.route("/")
def index():
    return jsonify({"status": "ok", "endpoint": "/messages"})

@app.route("/messages", methods=["GET"])
def get_messages():
    with lock:
        results = []
        res_lock = Lock()

        def worker(fn):
            try:
                data = fn()
                with res_lock:
                    results.extend(data)
            except Exception:
                pass

        threads = [
            Thread(target=worker, args=(lambda: [normalize(x) for x in fetch_esim()],)),
            Thread(target=worker, args=(fetch_container,)),
            Thread(target=worker, args=(fetch_numberpanel,)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=12)

        all_otps = dedupe(results)
        all_otps.sort(key=lambda x: x.get("time") or "", reverse=True)
        last_time = all_otps[0]["time"] if all_otps else None

        payload = {
            "meta": {"code": 200, "status": "ok"},
            "data": {"cached": False, "otps": all_otps},
            "last_time": last_time,
        }

        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        return Response(body, status=200, content_type="application/json; charset=utf-8")

@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
