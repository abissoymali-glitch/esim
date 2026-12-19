from flask import Flask, jsonify, request, Response
import requests
import time
import json
from datetime import datetime, timedelta, timezone
from threading import Lock
import os
from collections import defaultdict

app = Flask(__name__)
app.json.ensure_ascii = False

API_URL = "https://esim-sms.com/api/messages/cdr"
API_TOKEN = "AGT-Aap2ftnfmbkAwDL6SdMZPvj9IRyV1y2N"
PAGE_SIZE = 500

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
session = requests.Session()
last_good_rows = []

def fetch_recent():
    global last_good_rows
    start_date = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for attempt in range(3):
        try:
            response = session.get(
                API_URL,
                headers={"X-API-Token": API_TOKEN},
                params={"startDate": start_date, "pageSize": PAGE_SIZE},
                timeout=12,
            )
            if response.status_code == 429:
                time.sleep(int(response.headers.get("Retry-After", 30)))
                continue
            if response.status_code == 400:
                return last_good_rows
            response.raise_for_status()
            data = response.json()
            if isinstance(data, list) and data:
                last_good_rows = data
                return data
            elif isinstance(data, dict) and data.get("data"):
                rows = data["data"]
                if rows:
                    last_good_rows = rows
                return rows
            time.sleep(1)
        except requests.RequestException:
            time.sleep(1)
    return last_good_rows

@app.route("/messages", methods=["GET"])
def get_messages():
    with lock:
        rows = fetch_recent()
        otps = []
        for row in rows:
            otps.append({
                "number": row.get("number", ""),
                "message": row.get("message", ""),
                "otp_id": f'{row.get("number", "")}{int(time.time() * 1000)}',
                "cli": row.get("cli", ""),
                "time": row.get("time", ""),
            })

        last_time = rows[0]["time"] if rows and "time" in rows[0] else None
        payload = {
            "meta": {"code": 200, "status": "ok"},
            "data": {"cached": False, "otps": otps},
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
