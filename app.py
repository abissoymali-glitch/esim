from flask import Flask, jsonify, request
import requests
import time
from datetime import datetime, timedelta, timezone
from threading import Lock
import os
from collections import defaultdict

app = Flask(__name__)

API_URL = "https://esim-sms.com/api/messages/cdr"
API_TOKEN = "AGT-Aap2ftnfmbkAwDL6SdMZPvj9IRyV1y2N"
PAGE_SIZE = 200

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

lock = Lock()

def fetch_recent():
    start_date = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    response = requests.get(
        API_URL,
        headers={"X-API-Token": API_TOKEN},
        params={"startDate": start_date, "pageSize": PAGE_SIZE},
        timeout=30,
    )
    if response.status_code == 429:
        time.sleep(int(response.headers.get("Retry-After", 60)))
        return fetch_recent()
    if response.status_code == 400:
        return []
    response.raise_for_status()
    return response.json()

@app.route("/messages", methods=["GET"])
def get_messages():
    with lock:
        rows = fetch_recent()
        messages = []
        for row in reversed(rows):
            messages.append({
                "time": row.get("time"),
                "number": row.get("number"),
                "cli": row.get("cli"),
                "range": row.get("range"),
                "message": row.get("message") or row.get("text") or row.get("body") or row.get("sms"),
                "code": row.get("code") or row.get("otp"),
                "id": row.get("id") or row.get("_id"),
            })
        last_time = rows[0]["time"] if rows else None
        return jsonify({"messages": messages, "last_time": last_time})

@app.route("/debug", methods=["GET"])
def debug():
    rows = fetch_recent()
    return jsonify({"count": len(rows), "raw": rows[:5]})

@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
