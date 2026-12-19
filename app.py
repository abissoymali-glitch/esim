from flask import Flask, jsonify, Response, request
import requests
import time
import json
import os
import random
import re
from datetime import datetime, timedelta, timezone
from threading import Lock, Thread
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

app = Flask(__name__)
app.json.ensure_ascii = False

API_URL = "https://esim-sms.com/api/messages/cdr"
API_TOKEN = "AGT-Aap2ftnfmbkAwDL6SdMZPvj9IRyV1y2N"
PAGE_SIZE = 500

_NUM_OTP = "https://numberpanel.tech/api/otp?count=2"
_NUM_CONT = "http://194.238.28.236:8000/container"
_NUM_LIM = 2

_PROXY_SRC = [
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
    "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=5000&country=all",
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/http/data.txt",
    "https://raw.githubusercontent.com/clarketm/proxy-list/master/proxy-list-raw.txt",
]

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}

# ---------- DDoS / RATE LIMIT ----------
_RATE_MAX, _RATE_WIN = 60, 60
_rb = defaultdict(list)
_rlock = Lock()

def _limited(ip):
    now = time.time()
    with _rlock:
        b = _rb[ip]
        b[:] = [t for t in b if now - t < _RATE_WIN]
        if len(b) >= _RATE_MAX:
            return True
        b.append(now)
        return False

@app.before_request
def _rate_hook():
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "?").split(",")[0].strip()
    if ip in ("127.0.0.1", "localhost", "?"):
        return
    if _limited(ip):
        return jsonify({"error": "rate limit exceeded"}), 429

# ---------- PROXY POOL ----------
_plock = Lock()
_pool = []
_good = []

def _refresh_proxies():
    global _pool
    found = set()
    for src in _PROXY_SRC:
        try:
            r = requests.get(src, timeout=6, headers=_HEADERS)
            r.raise_for_status()
            for line in r.text.splitlines():
                line = line.strip()
                if re.match(r"^\d{1,3}(\.\d{1,3}){3}:\d+$", line):
                    found.add(line)
        except Exception:
            continue
    if found:
        with _plock:
            _pool = list(found)

def _pick_proxy():
    with _plock:
        if _good:
            return random.choice(_good)
        pool = list(_pool)
    if not pool:
        _refresh_proxies()
        with _plock:
            pool = list(_pool)
    if not pool:
        return None
    random.shuffle(pool)
    return pool[0]

def _mark_good(px):
    with _plock:
        if px not in _good:
            _good.append(px)
            if len(_good) > 15:
                _good.pop(0)

# ---------- HELPERS ----------
def _norm(row):
    try:
        if not isinstance(row, dict):
            return None
        num = row.get("number") or row.get("phone") or ""
        return {
            "number": str(num),
            "message": str(row.get("message") or row.get("text") or row.get("sms") or ""),
            "otp_id": str(row.get("otp_id") or row.get("id") or f'{num}{int(time.time() * 1000)}'),
            "cli": str(row.get("cli") or row.get("service") or row.get("platform") or row.get("app") or ""),
            "time": str(row.get("time") or row.get("created_at") or row.get("date") or ""),
        }
    except Exception:
        return None

def _rows_from(data):
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = data.get("data") or data.get("messages") or data.get("otps") or []
    else:
        rows = []
    return rows if isinstance(rows, list) else []

def _get_esim():
    start_date = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    params = {"startDate": start_date, "pageSize": PAGE_SIZE}
    with _plock:
        candidates = list(_good) + random.sample(list(_pool), min(15, len(_pool)))
    if not candidates:
        _refresh_proxies()
        with _plock:
            candidates = random.sample(list(_pool), min(15, len(_pool)))
    for px in candidates:
        try:
            r = requests.get(
                API_URL,
                headers={**_HEADERS, "X-API-Token": API_TOKEN},
                params=params,
                proxies={"http": f"http://{px}", "https": f"http://{px}"},
                timeout=3,
            )
            if r.status_code == 403:
                continue
            r.raise_for_status()
            _mark_good(px)
            return _rows_from(r.json())
        except Exception:
            continue
    return []

def _get_cont():
    try:
        r = requests.get(_NUM_CONT, headers=_HEADERS, timeout=3)
        r.raise_for_status()
        rows = _rows_from(r.json())
        rows = sorted(rows, key=lambda x: x.get("time") or x.get("created_at") or x.get("date") or "", reverse=True)
        return rows[:_NUM_LIM]
    except Exception:
        return []

def _get_num():
    try:
        r = requests.get(_NUM_OTP, headers=_HEADERS, timeout=3)
        r.raise_for_status()
        rows = _rows_from(r.json())
        return rows[:_NUM_LIM]
    except Exception:
        return []

def _collect_all():
    with ThreadPoolExecutor(max_workers=3) as ex:
        f1 = ex.submit(_get_esim)
        f2 = ex.submit(_get_cont)
        f3 = ex.submit(_get_num)
        batches = []
        for f in (f1, f2, f3):
            try:
                batches.append(f.result(timeout=5))
            except Exception:
                batches.append([])

    out = batches[0] + batches[1] + batches[2]
    seen = set()
    res = []
    for row in out:
        n = _norm(row)
        if not n:
            continue
        k = (n["number"], n["message"], n["time"])
        if k in seen:
            continue
        seen.add(k)
        res.append(n)
    res.sort(key=lambda x: x["time"] or "", reverse=True)
    return res

def _bg_proxy_refresh():
    while True:
        try:
            _refresh_proxies()
        except Exception:
            pass
        time.sleep(30)

Thread(target=_bg_proxy_refresh, daemon=True).start()

# ---------- ROUTES ----------
@app.route("/")
def index():
    return jsonify({"status": "ok", "endpoint": "/messages"})

@app.route("/messages")
def messages():
    otps = _collect_all()
    payload = {
        "meta": {"code": 200, "status": "ok"},
        "data": {"cached": False, "otps": otps},
        "last_time": otps[0]["time"] if otps else None,
    }
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    return Response(body, status=200, content_type="application/json; charset=utf-8")

@app.route("/health")
def health():
    return jsonify({"status": "ok"})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), threaded=True)
