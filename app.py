from flask import Flask, jsonify, request, Response
import requests
import time
import json
from datetime import datetime, timedelta, timezone
from threading import Lock
from concurrent.futures import ThreadPoolExecutor, as_completed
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
last_good_rows = []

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
    global last_good_rows
    start_date = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for _ in range(2):
        try:
            r = requests.get(
                API_URL,
                headers={"X-API-Token": API_TOKEN},
                params={"startDate": start_date, "pageSize": PAGE_SIZE},
                timeout=6,
            )
            if r.status_code == 429:
                time.sleep(2)
                continue
            if r.status_code == 400:
                return last_good_rows
            r.raise_for_status()
            data = r.json()
            rows = data if isinstance(data, list) else data.get("data") or []
            if rows:
                last_good_rows = rows
                return rows
            return last_good_rows
        except requests.RequestException:
            time.sleep(0.5)
    return last_good_rows

def fetch_container():
    try:
        r = requests.get(CONTAINER_URL, timeout=6)
        r.raise_for_status()
        data = r.json()
        rows = data if isinstance(data, list) else (data.get("messages") or data.get("otps") or data.get("data") or [])
        rows = sorted(rows, key=lambda x: x.get("time") or x.get("created_at") or x.get("date") or "", reverse=True)
        return [normalize(x) for x in rows[:CONTAINER_LIMIT]]
    except Exception:
        return []

def fetch_numberpanel():
    try:
        r = requests.get(NUMPANEL_URL, timeout=6)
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
        with ThreadPoolExecutor(max_workers=3) as ex:
            futs = [
                ex.submit(fetch_container),
                ex.submit(fetch_numberpanel),
                ex.submit(lambda: [normalize(x) for x in fetch_esim()]),
            ]
            for f in as_completed(futs, timeout=9):
                try:
                    results.extend(f.result())
                except Exception:
                    pass

        all_otps = dedupe(results)
        last_time = max((o["time"] for o in all_otps if o["time"]), default=None)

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
