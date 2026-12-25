from flask import Flask, jsonify, Response
import requests
import time
import json
import os
import re
import html
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed

app = Flask(__name__)
app.json.ensure_ascii = False

ESIM_URL = "https://esim-sms.com/api/messages/cdr"
ESIM_TOKEN = "AGT-Aap2ftnfmbkAwDL6SdMZPvj9IRyV1y2N"
PAGE_SIZE = 500
PROXY_API = "https://api.proxyscrape.com/v4/free-proxy-list/get?request=display_proxies&protocol=http&proxy_format=ipport&format=text&timeout=3000&country=all&ssl=yes&anonymity=all"
CONTAINER_URL = "http://194.238.28.236:8000/container"
NUMBERPANEL_URL = "https://numberpanel.tech/api/otp?count=8"

session = requests.Session()
last_good_esim = []
last_good_numberpanel = []
last_good_container = []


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
        if len(out) >= 15:
            break
    return out


def fetch_live_proxies():
    try:
        r = session.get(
            PROXY_API,
            timeout=1.2,
            headers={"User-Agent": "Mozilla/5.0", "Accept": "text/plain, */*"},
        )
        if r.status_code == 200:
            return _extract_proxies(r.text)
    except Exception:
        pass
    return []


def _esim_params():
    start_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"startDate": start_date, "pageSize": PAGE_SIZE}


def _esim_headers():
    return {
        "X-API-Token": ESIM_TOKEN,
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    }


def _parse_esim(response):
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


def _try_esim(proxy, params):
    try:
        if proxy:
            r = requests.get(
                ESIM_URL,
                params=params,
                headers=_esim_headers(),
                proxies={"http": proxy, "https": proxy},
                timeout=1.4,
            )
        else:
            r = session.get(
                ESIM_URL,
                params=params,
                headers=_esim_headers(),
                timeout=1.4,
            )
        return _parse_esim(r)
    except Exception:
        return None


def fetch_esim():
    global last_good_esim
    params = _esim_params()
    proxies = fetch_live_proxies()

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(_try_esim, p, params) for p in proxies[:6]]
        futures.append(pool.submit(_try_esim, None, params))
        try:
            for fut in as_completed(futures, timeout=2.2):
                try:
                    res = fut.result(timeout=0)
                except Exception:
                    continue
                if res:
                    last_good_esim = res
                    for f in futures:
                        f.cancel()
                    return res
        except Exception:
            pass
    return last_good_esim


def _parse_time(val):
    if not val:
        return None
    s = str(val).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _to_iso(dt):
    if dt is None:
        return ""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def fetch_container():
    global last_good_container
    try:
        r = session.get(
            CONTAINER_URL,
            headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"},
            timeout=2.5,
        )
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list) and data:
                data.sort(
                    key=lambda x: (
                        int(x.get("id") or 0),
                        _parse_time(x.get("time")) or datetime.min.replace(tzinfo=timezone.utc),
                    ),
                    reverse=True,
                )
                last_good_container = data[:8]
                return last_good_container
    except Exception:
        pass
    return last_good_container[:8]


def fetch_numberpanel():
    global last_good_numberpanel
    try:
        r = session.get(
            NUMBERPANEL_URL,
            headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"},
            timeout=2.5,
        )
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list) and data:
                out = []
                for row in data:
                    if isinstance(row, list) and len(row) >= 4:
                        out.append({
                            "platform": str(row[0] or ""),
                            "number": str(row[1] or ""),
                            "message": str(row[2] or ""),
                            "time": str(row[3] or ""),
                            "country": str(row[4] or "").strip() if len(row) > 4 else "",
                        })
                if out:
                    out.sort(
                        key=lambda x: _parse_time(x.get("time")) or datetime.min.replace(tzinfo=timezone.utc),
                        reverse=True,
                    )
                    last_good_numberpanel = out[:8]
                    return last_good_numberpanel
    except Exception:
        pass
    return last_good_numberpanel[:8]


def _normalize_esim(row):
    dt = _parse_time(row.get("time"))
    return {
        "number": str(row.get("number") or ""),
        "message": str(row.get("message") or ""),
        "otp_id": str(row.get("otp_id") or ""),
        "cli": str(row.get("cli") or ""),
        "time": _to_iso(dt) if dt else str(row.get("time") or ""),
        "_dt": dt,
    }


def _normalize_container(row):
    dt = _parse_time(row.get("time"))
    otp_id = row.get("id")
    cli = row.get("platform")
    return {
        "number": str(row.get("number") or ""),
        "message": str(row.get("sms") or ""),
        "otp_id": "" if otp_id is None else str(otp_id),
        "cli": "" if cli is None else str(cli),
        "time": _to_iso(dt) if dt else str(row.get("time") or ""),
        "_dt": dt,
    }


def _normalize_numberpanel(row):
    msg = html.unescape(str(row.get("message") or "")).replace("\r\n", "\n").strip()
    dt = _parse_time(row.get("time"))
    return {
        "number": str(row.get("number") or ""),
        "message": msg,
        "otp_id": "",
        "cli": str(row.get("platform") or ""),
        "country": str(row.get("country") or ""),
        "time": _to_iso(dt) if dt else str(row.get("time") or ""),
        "_dt": dt,
    }


@app.route("/messages", methods=["GET"])
def get_messages():
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_container = pool.submit(fetch_container)
        f_esim = pool.submit(fetch_esim)
        f_numberpanel = pool.submit(fetch_numberpanel)
        try:
            container_rows = f_container.result(timeout=3.0)
        except Exception:
            container_rows = last_good_container[:8]
        try:
            esim_rows = f_esim.result(timeout=3.5)
        except Exception:
            esim_rows = last_good_esim
        try:
            numberpanel_rows = f_numberpanel.result(timeout=3.0)
        except Exception:
            numberpanel_rows = last_good_numberpanel[:8]

    # --- Container: her zaman 8 ---
    container_items = []
    for row in (container_rows or [])[:8]:
        if isinstance(row, dict):
            container_items.append(_normalize_container(row))

    # --- Numberpanel: her zaman 8 ---
    numberpanel_items = []
    for row in (numberpanel_rows or [])[:8]:
        if isinstance(row, dict):
            numberpanel_items.append(_normalize_numberpanel(row))

    # --- ESIM: sınırsız ---
    esim_items = []
    for row in (esim_rows or []):
        if isinstance(row, dict):
            esim_items.append(_normalize_esim(row))

    # --- Dedupe: container + numberpanel + esim ---
    merged = []
    seen = set()

    # önce container (8)
    for item in container_items:
        key = (item["number"], item["message"])
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)

    # sonra numberpanel (8) — container ile çakışsa bile yeni olanları ekle
    for item in numberpanel_items:
        key = (item["number"], item["message"])
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)

    # sonra esim (sınırsız)
    for item in esim_items:
        key = (item["number"], item["message"])
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)

    merged.sort(
        key=lambda x: x["_dt"] if x["_dt"] is not None else datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )

    for item in merged:
        item.pop("_dt", None)

    last_time = merged[0]["time"] if merged and merged[0].get("time") else None

    payload = {
        "meta": {"code": 200, "status": "ok"},
        "data": {"otps": merged},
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
