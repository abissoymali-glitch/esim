from flask import Flask, jsonify, Response
import requests
import time
import json
import os
import re
from datetime import datetime, timedelta, timezone
from threading import Lock
from concurrent.futures import ThreadPoolExecutor

app = Flask(__name__)
app.json.ensure_ascii = False

API_URL = "https://esim-sms.com/api/messages/cdr"
API_TOKEN = "AGT-Aap2ftnfmbkAwDL6SdMZPvj9IRyV1y2N"
PAGE_SIZE = 500

PROXY_SOURCES = [
    "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=5000&country=all&ssl=yes&anonymity=all",
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/http/data.txt",
]

lock = Lock()
session = requests.Session()
last_good_rows = []


def _extract_proxy(text):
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
        if len(out) >= 120:
            break
    return out


def fetch_proxy_list():
    proxies = []
    for url in PROXY_SOURCES:
        try:
            r = session.get(url, timeout=5, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 200:
                proxies.extend(_extract_proxy(r.text))
        except Exception:
            continue
    seen = set()
    unique = []
    for p in proxies:
        if p in seen:
            continue
        seen.add(p)
        unique.append(p)
    return unique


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
        r = session.get(API_URL, params=params, headers=_headers(), timeout=8)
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
            timeout=6,
        )
        return _parse_response(r)
    except Exception:
        return None


def fetch_recent():
    global last_good_rows
    params = _build_params()

    direct = _try_direct(params)
    if direct is not None:
        if direct:
            last_good_rows = direct
        return direct

    proxy_list = fetch_proxy_list()
    if proxy_list:
        found = None
        with ThreadPoolExecutor(max_workers=12) as pool:
            futures = [pool.submit(_try_proxy, p, params) for p in proxy_list[:60]]
            for fut in futures:
                try:
                    res = fut.result(timeout=7)
                except Exception:
                    continue
                if res:
                    found = res
                    break
        if found:
            last_good_rows = found
            return found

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
