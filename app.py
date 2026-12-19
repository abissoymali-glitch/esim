import json
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone

import requests
from flask import Flask, Response

app = Flask(__name__)

SOURCE_A_URL = "https://esim-sms.com/api/messages/cdr"
SOURCE_A_TOKEN = "AGT-Aap2ftnfmbkAwDL6SdMZPvj9IRyV1y2N"
SOURCE_B_URL = "http://194.238.28.236:8000/container"
SOURCE_C_URL = "https://numberpanel.tech/api/otp?count=2"

REQUEST_TIMEOUT = 4
TOTAL_WAIT = 5

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
}


def _iso_now_minus_24h():
    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=24)
    return start.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _parse_time(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except Exception:
            return None
    if isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            return None
    return None


def _to_iso(dt):
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _normalize(number, message, otp_id, cli, time_value):
    dt = _parse_time(time_value)
    return {
        "number": "" if number is None else str(number),
        "message": "" if message is None else str(message),
        "otp_id": "" if otp_id is None else str(otp_id),
        "cli": "" if cli is None else str(cli),
        "time": _to_iso(dt) if dt is not None else ("" if time_value is None else str(time_value)),
        "_dt": dt,
    }


def _fetch_a():
    try:
        params = {"startDate": _iso_now_minus_24h(), "pageSize": 500}
        headers = dict(DEFAULT_HEADERS)
        headers["X-API-Token"] = SOURCE_A_TOKEN
        resp = requests.get(SOURCE_A_URL, params=params, headers=headers, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            return []
        payload = resp.json()
        items = payload.get("data") or []
        out = []
        for item in items:
            if not isinstance(item, dict):
                continue
            out.append(
                _normalize(
                    item.get("number"),
                    item.get("message"),
                    None,
                    item.get("cli"),
                    item.get("time"),
                )
            )
        return out
    except Exception:
        return []


def _fetch_b():
    try:
        resp = requests.get(SOURCE_B_URL, headers=DEFAULT_HEADERS, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            return []
        payload = resp.json()
        if not isinstance(payload, list):
            return []
        parsed = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            dt = _parse_time(item.get("time"))
            parsed.append((dt, item))
        parsed.sort(
            key=lambda x: (x[0] is not None, x[0] if x[0] is not None else datetime.min.replace(tzinfo=timezone.utc)),
            reverse=True,
        )
        out = []
        for dt, item in parsed[:2]:
            out.append(
                _normalize(
                    item.get("number"),
                    item.get("sms"),
                    item.get("id"),
                    item.get("platform"),
                    item.get("time"),
                )
            )
        return out
    except Exception:
        return []


def _extract_otps(payload):
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict):
            otps = data.get("otps")
            if isinstance(otps, list):
                return otps
        if isinstance(payload.get("otps"), list):
            return payload.get("otps")
    if isinstance(payload, list):
        return payload
    return []


def _fetch_c():
    try:
        resp = requests.get(SOURCE_C_URL, headers=DEFAULT_HEADERS, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            return []
        payload = resp.json()
        otps = _extract_otps(payload)
        out = []
        for item in otps[:2]:
            if not isinstance(item, dict):
                continue
            out.append(
                _normalize(
                    item.get("number"),
                    item.get("message"),
                    item.get("otp_id"),
                    None,
                    item.get("time"),
                )
            )
        return out
    except Exception:
        return []


def _collect_all():
    results = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [
            pool.submit(_fetch_a),
            pool.submit(_fetch_b),
            pool.submit(_fetch_c),
        ]
        done, _ = wait(futures, timeout=TOTAL_WAIT)
        for fut in done:
            try:
                results.extend(fut.result(timeout=0))
            except Exception:
                continue
    return results


def _dedupe_and_sort(items):
    seen = set()
    unique = []
    for item in items:
        key = (item.get("number", ""), item.get("message", ""), item.get("time", ""))
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)

    def sort_key(item):
        dt = item.get("_dt")
        if dt is None:
            return (0, datetime.min.replace(tzinfo=timezone.utc))
        return (1, dt)

    unique.sort(key=sort_key, reverse=True)
    return unique


def _strip_internal(item):
    return {
        "number": item.get("number", ""),
        "message": item.get("message", ""),
        "otp_id": item.get("otp_id", ""),
        "cli": item.get("cli", ""),
        "time": item.get("time", ""),
    }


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
    try:
        collected = _collect_all()
        merged = _dedupe_and_sort(collected)
        otps = [_strip_internal(item) for item in merged]
    except Exception:
        otps = []

    last_time = otps[0]["time"] if otps else None
    if last_time == "":
        last_time = None

    payload = {
        "meta": {"code": 200, "status": "ok"},
        "data": {"otps": otps},
        "last_time": last_time,
    }
    return _json_response(payload)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
