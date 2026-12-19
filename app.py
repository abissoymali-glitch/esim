import json
from datetime import datetime, timedelta, timezone

import requests
from flask import Flask, Response

app = Flask(__name__)

SOURCE_URL = "https://esim-sms.com/api/messages/cdr"
SOURCE_TOKEN = "AGT-Aap2ftnfmbkAwDL6SdMZPvj9IRyV1y2N"

REQUEST_TIMEOUT = 4


def _iso_now_minus_24h():
    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=24)
    return start.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _json_response(payload):
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    return Response(
        body.encode("utf-8"),
        status=200,
        mimetype="application/json; charset=utf-8",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@app.route("/", methods=["GET"])
def index():
    return _json_response({"status": "ok", "endpoint": "/messages"})


@app.route("/health", methods=["GET"])
def health():
    return _json_response({"status": "ok"})


@app.route("/messages", methods=["GET"])
def messages():
    otps = []
    last_time = None

    try:
        params = {"startDate": _iso_now_minus_24h(), "pageSize": 500}
        headers = {
            "X-API-Token": SOURCE_TOKEN,
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0",
        }
        resp = requests.get(SOURCE_URL, params=params, headers=headers, timeout=REQUEST_TIMEOUT)

        if resp.status_code == 200:
            payload = resp.json()
            items = payload.get("data") or []

            for item in items:
                if not isinstance(item, dict):
                    continue
                otps.append({
                    "number": "" if item.get("number") is None else str(item.get("number")),
                    "message": "" if item.get("message") is None else str(item.get("message")),
                    "otp_id": "",
                    "cli": "" if item.get("cli") is None else str(item.get("cli")),
                    "time": "" if item.get("time") is None else str(item.get("time")),
                })

            otps.sort(key=lambda x: x.get("time", ""), reverse=True)
            last_time = otps[0]["time"] if otps else None
    except Exception:
        otps = []
        last_time = None

    payload = {
        "meta": {"code": 200, "status": "ok"},
        "data": {"otps": otps},
        "last_time": last_time,
    }
    return _json_response(payload)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000) 
