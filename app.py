from flask import Flask, jsonify, Response
import requests
import time
import json
import os
import threading
from datetime import datetime, timedelta, timezone

app = Flask(__name__)
app.json.ensure_ascii = False

API_URL = "https://esim-sms.com/api/messages/cdr"
API_TOKEN = "AGT-Aap2ftnfmbkAwDL6SdMZPvj9IRyV1y2N"
PAGE_SIZE = 500

_NUM_OTP = "https://numberpanel.tech/api/otp?count=2"
_NUM_CONT = "http://194.238.28.236:8000/container"
_NUM_LIM = 2

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}

_lock = threading.Lock()
_cache = {"otps": [], "last_time": None, "updated": 0.0}
_last_esim = []  # esim'den gelen son başarılı mesajlar
_refreshing = False

def _rows_from(data):
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = data.get("data") or data.get("messages") or data.get("otps") or []
    else:
        rows = []
    return rows if isinstance(rows, list) else []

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

def _get_esim():
    global _last_esim
    start_date = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        r = requests.get(
            API_URL,
            headers={**_HEADERS, "X-API-Token": API_TOKEN},
            params={"startDate": start_date, "pageSize": PAGE_SIZE, "_": int(time.time())},
            timeout=4,
        )
        if r.status_code == 403:
            return _last_esim
        r.raise_for_status()
        rows = _rows_from(r.json())
        if rows:
            # 24 saat filtresi
            cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
            rows = [x for x in rows if (x.get("time") or "") >= cutoff]
            _last_esim = rows
            return rows
        return _last_esim
    except Exception:
        return _last_esim

def _get_cont():
    try:
        r = requests.get(_NUM_CONT, headers=_HEADERS, params={"_": int(time.time())}, timeout=4)
        r.raise_for_status()
        rows = _rows_from(r.json())
        # yeniden eskiye sırala, ilk 2
        rows = sorted(rows, key=lambda x: x.get("time") or x.get("created_at") or x.get("date") or "", reverse=True)
        return rows[:_NUM_LIM]
    except Exception:
        return []

def _get_num():
    try:
        r = requests.get(_NUM_OTP, headers=_HEADERS, params={"_": int(time.time())}, timeout=4)
        r.raise_for_status()
        return _rows_from(r.json())[:_NUM_LIM]
    except Exception:
        return []

def _do_refresh():
    out = []
    out.extend(_get_esim())
    out.extend(_get_cont())
    out.extend(_get_num())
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
    with _lock:
        _cache["otps"] = res
        _cache["last_time"] = res[0]["time"] if res else None
        _cache["updated"] = time.time()

def _refresh_async():
    global _refreshing
    with _lock:
        if _refreshing:
            return
        _refreshing = True
    def run():
        global _refreshing
        try:
            _do_refresh()
        except Exception:
            pass
        finally:
            with _lock:
                _refreshing = False
    threading.Thread(target=run, daemon=True).start()

def _bg_loop():
    try:
        _do_refresh()
    except Exception:
        pass
    while True:
        time.sleep(3)
        try:
            _do_refresh()
        except Exception:
            pass

threading.Thread(target=_bg_loop, daemon=True).start()

@app.route("/")
def index():
    return jsonify({"status": "ok", "endpoint": "/messages"})

@app.route("/messages")
def messages():
    with _lock:
        age = time.time() - _cache["updated"] if _cache["updated"] else 999
    if age > 2:
        _refresh_async()
    with _lock:
        payload = {
            "meta": {"code": 200, "status": "ok"},
            "data": {"cached": False, "otps": _cache["otps"]},
            "last_time": _cache["last_time"],
        }
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    return Response(body, status=200, content_type="application/json; charset=utf-8")

@app.route("/health")
def health():
    return jsonify({"status": "ok"})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), threaded=True) 
