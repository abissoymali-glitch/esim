from flask import Flask, jsonify, Response
import requests
import time
import json
import os
import re
from datetime import datetime, timedelta, timezone
from threading import Lock, Event
from concurrent.futures import ThreadPoolExecutor, as_completed

app = Flask(__name__)
app.json.ensure_ascii = False

API_URL = "https://esim-sms.com/api/messages/cdr"
API_TOKEN = "AGT-Aap2ftnfmbkAwDL6SdMZPvj9IRyV1y2N"
PAGE_SIZE = 500

PROXY_API = "https://api.proxyscrape.com/v4/free-proxy-list/get?request=display_proxies&protocol=http&proxy_format=ipport&format=text&timeout=5000&country=all&ssl=yes&anonymity=all"

lock = Lock()
session = requests.Session()
last_good_rows = []


def _extract_proxies(text):
    if not text:
        return []
    matches = re.findall(r"(\d{1,3}(?:\.\d{1,3}){3}:\d{2,5})", text)
    seen = set()
    out = []
    for m in matches:
        if m in seen:
            continue
        seen.add(m)
        out.append(f"http://{m}")
        if len(out) >= 30:
            break
    return out


def fetch_live_proxies():
    try:
        r = session.get(
            PROXY_API,
            timeout=2.5,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "text/plain, */*",
            },
        )
        if r.status_code == 200:
            return _extract_proxies(r.text)
    except Exception:
        pass
    return []


def _build_params():
    start_date = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"startDate": start_date, "pageSize": PAGE_SIZE}


def _headers():
    return {
        "X-API-Token": API_TOKEN,
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    }


def _parse_response(response):
    if response.status_code != 200:
        return None
    try:
        data = response.json()
    except Exception:
        return None
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        rows = data.get("data")
        if isinstance(rows, list):
            return rows
    return None


def _try_direct(params):
    try:
        r = session.get(API_URL, params=params, headers=_headers(), timeout=2.5)
        return _parse_response(r)
    except Exception:
        return None


def _try_proxy(proxy, params):
    try:
        r = requests.get(
            API_URL,
            params=params,
            headers=_headers(),
            proxies={"http": proxy, "https": proxy},
            timeout=2.5,
        )
        return _parse_response(r)
    except Exception:
        return None


def fetch_recent():
    global last_good_rows
    params = _build_params()

    direct = _try_direct(params)
    if direct:
        last_good_rows = direct
        return direct

    proxies = fetch_live_proxies()
    if not proxies:
        return last_good_rows

    stop_event = Event()
    result_holder = {"rows": None}

    def worker(proxy):
        if stop_event.is_set():
            return None
        res = _try_proxy(proxy, params)
        if res:
            if not stop_event.is_set():
                result_holder["rows"] = res
                stop_event.set()
            return res
        return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(worker, p) for p in proxies[:12]]
        try:
            for fut in as_completed(futures, timeout=4.0):
                try:
                    fut.result(timeout=0)
                except Exception:
                    continue
                if stop_event.is_set():
                    break
        except Exception:
            pass

    rows = result_holder["rows"]
    if rows:
        last_good_rows = rows
        return rows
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
                "number": str(row.get("number") or ""),
                "message": str(row.get("message") or ""),
                "otp_id": f'{row.get("number", "")}{int(time.time() * 1000)}',
                "cli": str(row.get("cli") or ""),
                "time": str(row.get("time") or ""),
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
