from flask import Flask, jsonify, Response
import requests
import time
import json
import os
from datetime import datetime, timedelta, timezone
from threading import Lock

app = Flask(__name__)
app.json.ensure_ascii = False

API_URL = "https://esim-sms.com/api/messages/cdr"
API_TOKEN = "AGT-Aap2ftnfmbkAwDL6SdMZPvj9IRyV1y2N"
PAGE_SIZE = 500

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
                headers={
                    "X-API-Token": API_TOKEN,
                    "Accept": "application/json",
                    "User-Agent": "Mozilla/5.0",
                },
                params={"startDate": start_date, "pageSize": PAGE_SIZE},
                timeout=10,
            )

            if response.status_code == 429:
                retry_after = int(response.headers.get("Retry-After", 5))
                time.sleep(min(retry_after, 10))
                continue

            if response.status_code == 400:
                return last_good_rows

            response.raise_for_status()
            data = response.json()

            if isinstance(data, list):
                if data:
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
            if not isinstance(row, dict):
                continue
            otps.append({
                "number": row.get("number", ""),
                "message": row.get("message", ""),
                "otp_id": f'{row.get("number", "")}{int(time.time() * 1000)}',
                "cli": row.get("cli", ""),
                "time": row.get("time", ""),
            })

        otps.sort(key=lambda x: x.get("time", ""), reverse=True)
        last_time = otps[0]["time"] if otps and otps[0].get("time") else None

        payload = {
            "meta": {"code": 200, "status": "ok"},
            "data": {"otps": otps},
            "last_time": last_time,
        }

        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        return Response(body, status=200, content_type="application/json; charset=utf-8")


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})


@app.route("/", methods=["GET"])
def index():
    return jsonify({"status": "ok", "endpoint": "/messages"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
