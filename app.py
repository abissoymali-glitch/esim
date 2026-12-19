from flask import Flask, jsonify
import requests
import time
from datetime import datetime, timedelta, timezone
from threading import Lock
import os

app = Flask(__name__)

API_URL = "https://esim-sms.com/api/messages/cdr"
API_TOKEN = "AGT-Aap2ftnfmbkAwDL6SdMZPvj9IRyV1y2N"
PAGE_SIZE = 200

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
