from flask import Flask, jsonify, request, Response
import requests
import time
import json
import html
from datetime import datetime, timedelta, timezone
from threading import Lock
import os
from collections import defaultdict

app = Flask(__name__)
app.config["JSON_AS_ASCII"] = False

API_URL = "https://esim-sms.com/api/messages/cdr"
API_TOKEN = "AGT-Aap2ftnfmbkAwDL6SdMZPvj9IRyV1y2N"
PAGE_SIZE = 200

# ---------- DDoS / RATE LIMIT ----------
RATE_LIMIT_MAX = 30
RATE_LIMIT_WINDOW = 60
rate_buckets = defaultdict(list)
rate_lock = Lock()

def is_rate_limited(ip):
    now = time.time()
    with rate_lock:
        bucket = rate_buckets[ip]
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

def fetch_recent():
    start_date = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    response = requests.get(
        API_URL,
        headers={"X-API-Token": API_TOKEN},
        params={"startDate": start_date, "pageSize": PAGE_SIZE},
        timeout=30,
    )
    if response.status_code == 429:
        time.sleep(int(response.headers.get("Retry-After", 60)))
        return fetch_recent()
    if response.status_code == 400:
        return []
    response.raise_for_status()
    return response.json()

def extract_code(msg):
    import re
    m = re.search(r"\b(\d{3}[- ]?\d{3})\b", msg)
    return m.group(1) if m else ""

@app.route("/messages", methods=["GET"])
def get_messages():
    with lock:
        rows = fetch_recent()
        otps = []
        for row in rows:
            msg = row.get("message", "")
            otps.append({
                "number": row.get("number", ""),
                "message": msg,
                "otp_id": f'{row.get("number", "")}{int(time.time() * 1000)}',
                "cli": row.get("cli", ""),
                "range": row.get("range", ""),
                "time": row.get("time", ""),
                "code": extract_code(msg),
            })

        last_time = rows[0]["time"] if rows else None
        payload = {
            "meta": {"code": 200, "status": "ok"},
            "data": {"cached": False, "otps": otps},
            "last_time": last_time,
        }

        # Tarayıcı HTML istiyorsa güzel görünüm, aksi halde JSON
        accept = request.headers.get("Accept", "")
        if "text/html" in accept:
            cards = ""
            for o in otps:
                msg = html.escape(o["message"])
                code = html.escape(o["code"])
                cards += f"""
                <div class="card">
                  <div class="row"><span class="label">Numara</span><span class="val">{html.escape(o['number'])}</span></div>
                  <div class="row"><span class="label">CLI</span><span class="val">{html.escape(o['cli'])}</span></div>
                  <div class="row"><span class="label">Kod</span><span class="code">{code}</span></div>
                  <div class="row"><span class="label">Zaman</span><span class="val">{html.escape(o['time'])}</span></div>
                  <div class="msg">{msg.replace(chr(10), '<br>')}</div>
                </div>"""
            page = f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SMS Otplar</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin:0; padding:16px; background:#0d1117; color:#e6edf3; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif; }}
  .head {{ display:flex; justify-content:space-between; align-items:center; margin-bottom:16px; }}
  .head h1 {{ font-size:20px; margin:0; }}
  .head a {{ color:#58a6ff; text-decoration:none; font-size:13px; }}
  .card {{ background:#161b22; border:1px solid #30363d; border-radius:12px; padding:14px; margin-bottom:12px; }}
  .row {{ display:flex; justify-content:space-between; padding:4px 0; font-size:14px; }}
  .label {{ color:#8b949e; }}
  .val {{ color:#e6edf3; font-family:'Courier New',monospace; }}
  .code {{ color:#3fb950; font-family:'Courier New',monospace; font-weight:700; font-size:16px; }}
  .msg {{ margin-top:10px; padding:10px; background:#0d1117; border:1px solid #30363d; border-radius:8px; font-size:14px; line-height:1.5; white-space:pre-wrap; word-break:break-word; }}
</style>
</head>
<body>
  <div class="head">
    <h1>SMS Otplar ({len(otps)})</h1>
    <a href="/messages?format=json">JSON</a>
  </div>
  {cards if cards else '<div class="card">Mesaj yok.</div>'}
</body>
</html>"""
            return Response(page, mimetype="text/html")

        return Response(
            json.dumps(payload, ensure_ascii=False, indent=2),
            mimetype="application/json",
        )

@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
