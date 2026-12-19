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

# ---------- DDoS / RATE LIMIT ----------
RATE_LIMIT_MAX = 30          # IP başına maksimum istek
RATE_LIMIT_WINDOW = 60       # saniye cinsinden pencere
rate_buckets = defaultdict(list)
rate_lock = Lock()

def is_rate_limited(ip):
    now = time.time()
    with rate_lock:
        bucket = rate_buckets[ip]
        # eski kayıtları temizle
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
last_time = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
seen = set()

def key(row):
    return (row["time"], row["range"], row["number"], row["cli"])

def fetch_since(start_date):
    response = requests.get(
        API_URL,
        headers={"X-API-Token": API_TOKEN},
        params={"startDate": start_date, "pageSize": PAGE_SIZE},
        timeout=30,
    )
    if response.status_code == 429:
        time.sleep(int(response.headers.get("Retry-After", 60)))
        return fetch_since(start_date)
    if response.status_code == 400:
        return []
    response.raise_for_status()
    return response.json()

@app.route("/messages", methods=["GET"])
def get_messages():
    global last_time, seen

    with lock:
        rows = fetch_since(last_time)
        new_rows = []
        for row in reversed(rows):
            if key(row) not in seen:
                new_rows.append({
                    "time": row["time"],
                    "number": row["number"],
                    "cli": row["cli"],
                    "range": row["range"],
                })
        if rows:
            last_time = rows[0]["time"]
            seen = {key(row) for row in rows if row["time"] == last_time}

        return jsonify({"messages": new_rows, "last_time": last_time})

@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port) 
