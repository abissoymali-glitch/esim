import os
import sqlite3
import secrets
import time
from datetime import datetime, timedelta, timezone
from threading import Lock
from functools import wraps

import requests
from flask import Flask, request, jsonify, render_template_string, redirect, url_for, make_response

app = Flask(__name__)

# ---------- AYARLAR ----------
API_URL = "https://esim-sms.com/api/messages/cdr"
API_TOKEN = "AGT-Aap2ftnfmbkAwDL6SdMZPvj9IRyV1y2N"
PAGE_SIZE = 200
ADMIN_PASSWORD = "ziya2020"
DB_PATH = os.environ.get("DB_PATH", "app.db")

# ---------- VERİTABANI ----------
def db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = db()
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram TEXT NOT NULL,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            api_key TEXT,
            created_at TEXT NOT NULL,
            decided_at TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS stats (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            site_visits INTEGER DEFAULT 0,
            key_logins INTEGER DEFAULT 0,
            api_calls INTEGER DEFAULT 0
        )
    """)
    c.execute("INSERT OR IGNORE INTO stats (id, site_visits, key_logins, api_calls) VALUES (1, 0, 0, 0)")
    conn.commit()
    conn.close()

init_db()

# ---------- STATE ----------
lock = Lock()
last_time = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
seen = set()

def row_key(row):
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

def bump_stat(field, amount=1):
    conn = db()
    conn.execute(f"UPDATE stats SET {field} = {field} + ? WHERE id = 1", (amount,))
    conn.commit()
    conn.close()

def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

# ---------- ADMIN AUTH ----------
def check_admin():
    pw = request.cookies.get("admin_pw")
    if pw == ADMIN_PASSWORD:
        return True
    auth = request.headers.get("X-Admin-Password")
    return auth == ADMIN_PASSWORD

def admin_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not check_admin():
            return redirect(url_for("admin_login"))
        return f(*args, **kwargs)
    return wrapper

# ---------- HTML ŞABLONLARI ----------
BASE_CSS = """
<style>
    * { box-sizing: border-box; }
    body {
        margin: 0; padding: 20px;
        background: #0d1117; color: #e6edf3;
        font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
        min-height: 100vh;
    }
    .container { max-width: 720px; margin: 0 auto; }
    h1 { font-size: 28px; margin-bottom: 8px; color: #fff; }
    h2 { font-size: 20px; margin: 24px 0 12px; color: #e6edf3; }
    .sub { color: #8b949e; margin-bottom: 24px; font-size: 14px; }
    input, textarea {
        width: 100%; padding: 12px 14px;
        background: #161b22; border: 1px solid #30363d;
        color: #e6edf3; border-radius: 8px;
        font-size: 15px; margin-bottom: 12px;
        font-family: inherit;
    }
    input:focus, textarea:focus { outline: none; border-color: #58a6ff; }
    textarea { min-height: 100px; resize: vertical; }
    button {
        background: #238636; color: #fff; border: none;
        padding: 12px 20px; border-radius: 8px;
        font-size: 15px; font-weight: 600; cursor: pointer;
        transition: background 0.15s;
    }
    button:hover { background: #2ea043; }
    button.secondary { background: #30363d; }
    button.secondary:hover { background: #484f58; }
    button.danger { background: #da3633; }
    button.danger:hover { background: #f85149; }
    .card {
        background: #161b22; border: 1px solid #30363d;
        border-radius: 10px; padding: 20px; margin-bottom: 16px;
    }
    .row { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
    .badge {
        display: inline-block; padding: 3px 10px; border-radius: 20px;
        font-size: 12px; font-weight: 600;
    }
    .badge.pending { background: #9e6a03; color: #fff; }
    .badge.accepted { background: #238636; color: #fff; }
    .badge.rejected { background: #da3633; color: #fff; }
    .key {
        background: #0d1117; border: 1px dashed #58a6ff;
        padding: 10px 14px; border-radius: 8px;
        font-family: 'Courier New', monospace; word-break: break-all;
        color: #58a6ff; margin-top: 8px;
    }
    .stat-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }
    .stat {
        background: #161b22; border: 1px solid #30363d;
        border-radius: 10px; padding: 16px; text-align: center;
    }
    .stat .num { font-size: 32px; font-weight: 700; color: #58a6ff; }
    .stat .label { font-size: 12px; color: #8b949e; margin-top: 4px; }
    .nav { display: flex; gap: 8px; margin-bottom: 20px; flex-wrap: wrap; }
    .nav a {
        padding: 8px 14px; border-radius: 8px;
        background: #21262d; color: #e6edf3; text-decoration: none;
        font-size: 14px;
    }
    .nav a.active { background: #238636; }
    .back { display: block; text-align: center; margin-top: 16px; color: #8b949e; text-decoration: none; font-size: 14px; }
    .back:hover { color: #58a6ff; }
    .error { color: #f85149; font-size: 14px; margin-bottom: 12px; }
    .success { color: #3fb950; font-size: 14px; margin-bottom: 12px; }
    .endpoint {
        background: #161b22; border: 1px solid #30363d;
        border-radius: 10px; padding: 16px; margin-bottom: 12px;
    }
    .endpoint code {
        display: block; background: #0d1117;
        padding: 8px 12px; border-radius: 6px;
        color: #79c0ff; margin-top: 6px;
        font-size: 14px;
    }
</style>
"""

# ---------- SAYFALAR ----------

INDEX_HTML = BASE_CSS + """
<div class="container">
    <h1>ESIM API</h1>
    <div class="sub">Erişim için kayıt ol veya key ile giriş yap</div>

    <div class="nav">
        <a href="/" class="active">Kayıt</a>
        <a href="/key-login">Key ile Giriş</a>
    </div>

    <div class="card">
        <h2 style="margin-top:0;">Kayıt Ol</h2>
        {% if error %}<div class="error">{{ error }}</div>{% endif %}
        {% if success %}<div class="success">{{ success }}</div>{% endif %}
        <form method="POST" action="/">
            <input type="text" name="telegram" placeholder="Telegram kullanıcı adı (@ornek)" required>
            <textarea name="reason" placeholder="API'yi kullanma amacınız..." required></textarea>
            <button type="submit">Tamam</button>
        </form>
    </div>
</div>
"""

KEY_LOGIN_HTML = BASE_CSS + """
<div class="container">
    <h1>Key ile Giriş</h1>
    <div class="sub">Kabul edilen API key'ini gir</div>

    <div class="card">
        {% if error %}<div class="error">{{ error }}</div>{% endif %}
        <form method="POST" action="/key-login">
            <input type="text" name="api_key" placeholder="API Key" required>
            <button type="submit">Giriş Yap</button>
        </form>
        <a class="back" href="/">← Ana menüye dön</a>
    </div>
</div>
"""

ADMIN_LOGIN_HTML = BASE_CSS + """
<div class="container">
    <h1>Admin Girişi</h1>
    <div class="card">
        {% if error %}<div class="error">{{ error }}</div>{% endif %}
        <form method="POST" action="/admin">
            <input type="password" name="password" placeholder="Şifre" required>
            <button type="submit">Giriş</button>
        </form>
        <a class="back" href="/">← Ana menüye dön</a>
    </div>
</div>
"""

ADMIN_PANEL_HTML = BASE_CSS + """
<div class="container">
    <h1>Admin Panel</h1>
    <div class="sub">İstekler, loglar ve istatistikler</div>

    <div class="nav">
        <a href="/admin/panel" class="active">İstekler</a>
        <a href="/admin/logs">Loglar</a>
        <a href="/admin/stats">İstatistikler</a>
        <a href="/admin/keys">Aktif Keyler</a>
        <a href="/admin/logout">Çıkış</a>
    </div>

    <h2>Bekleyen İstekler</h2>
    {% if pending %}
        {% for r in pending %}
        <div class="card">
            <div class="row">
                <div>
                    <strong>{{ r.telegram }}</strong>
                    <span class="badge pending">bekliyor</span>
                </div>
                <div style="font-size:12px;color:#8b949e;">{{ r.created_at }}</div>
            </div>
            <div style="color:#8b949e;margin-bottom:12px;">{{ r.reason }}</div>
            <form method="POST" action="/admin/accept/{{ r.id }}" style="display:inline;">
                <button type="submit">Kabul Et</button>
            </form>
            <form method="POST" action="/admin/reject/{{ r.id }}" style="display:inline;margin-left:8px;">
                <button type="submit" class="danger">Reddet</button>
            </form>
        </div>
        {% endfor %}
    {% else %}
        <div class="card" style="color:#8b949e;">Bekleyen istek yok.</div>
    {% endif %}

    <a class="back" href="/">← Ana menüye dön</a>
</div>
"""

ADMIN_LOGS_HTML = BASE_CSS + """
<div class="container">
    <h1>Admin Panel</h1>
    <div class="sub">Tüm kayıt logları</div>

    <div class="nav">
        <a href="/admin/panel">İstekler</a>
        <a href="/admin/logs" class="active">Loglar</a>
        <a href="/admin/stats">İstatistikler</a>
        <a href="/admin/keys">Aktif Keyler</a>
        <a href="/admin/logout">Çıkış</a>
    </div>

    {% if logs %}
        {% for r in logs %}
        <div class="card">
            <div class="row">
                <div>
                    <strong>{{ r.telegram }}</strong>
                    <span class="badge {{ r.status }}">{{ r.status }}</span>
                </div>
                <div style="font-size:12px;color:#8b949e;">{{ r.created_at }}</div>
            </div>
            <div style="color:#8b949e;margin-bottom:8px;">{{ r.reason }}</div>
            {% if r.api_key %}
            <div class="key">{{ r.api_key }}</div>
            {% endif %}
        </div>
        {% endfor %}
    {% else %}
        <div class="card" style="color:#8b949e;">Henüz log yok.</div>
    {% endif %}

    <a class="back" href="/">← Ana menüye dön</a>
</div>
"""

ADMIN_STATS_HTML = BASE_CSS + """
<div class="container">
    <h1>Admin Panel</h1>
    <div class="sub">İstatistikler</div>

    <div class="nav">
        <a href="/admin/panel">İstekler</a>
        <a href="/admin/logs">Loglar</a>
        <a href="/admin/stats" class="active">İstatistikler</a>
        <a href="/admin/keys">Aktif Keyler</a>
        <a href="/admin/logout">Çıkış</a>
    </div>

    <div class="stat-grid">
        <div class="stat">
            <div class="num">{{ stats.site_visits }}</div>
            <div class="label">Site Ziyareti</div>
        </div>
        <div class="stat">
            <div class="num">{{ stats.key_logins }}</div>
            <div class="label">Key Girişi</div>
        </div>
        <div class="stat">
            <div class="num">{{ stats.api_calls }}</div>
            <div class="label">API Çağrısı</div>
        </div>
        <div class="stat">
            <div class="num">{{ total_requests }}</div>
            <div class="label">Toplam İstek</div>
        </div>
        <div class="stat">
            <div class="num">{{ accepted_keys }}</div>
            <div class="label">Aktif Key</div>
        </div>
        <div class="stat">
            <div class="num">{{ pending_count }}</div>
            <div class="label">Bekleyen</div>
        </div>
    </div>

    <a class="back" href="/">← Ana menüye dön</a>
</div>
"""

ADMIN_KEYS_HTML = BASE_CSS + """
<div class="container">
    <h1>Admin Panel</h1>
    <div class="sub">Aktif keyler</div>

    <div class="nav">
        <a href="/admin/panel">İstekler</a>
        <a href="/admin/logs">Loglar</a>
        <a href="/admin/stats">İstatistikler</a>
        <a href="/admin/keys" class="active">Aktif Keyler</a>
        <a href="/admin/logout">Çıkış</a>
    </div>

    {% if keys %}
        {% for r in keys %}
        <div class="card">
            <div class="row">
                <div><strong>{{ r.telegram }}</strong> <span class="badge accepted">aktif</span></div>
                <div style="font-size:12px;color:#8b949e;">{{ r.decided_at }}</div>
            </div>
            <div class="key">{{ r.api_key }}</div>
        </div>
        {% endfor %}
    {% else %}
        <div class="card" style="color:#8b949e;">Aktif key yok.</div>
    {% endif %}

    <a class="back" href="/">← Ana menüye dön</a>
</div>
"""

DASHBOARD_HTML = BASE_CSS + """
<div class="container">
    <h1>Dashboard</h1>
    <div class="sub">Key doğrulandı. API'ye erişimin var.</div>

    <div class="card">
        <h2 style="margin-top:0;">API Endpoint</h2>
        <div class="endpoint">
            <strong>GET /messages</strong>
            <code>https://{{ host }}/messages?key={{ api_key }}</code>
            <div style="color:#8b949e;font-size:13px;margin-top:8px;">
                Yeni mesajları getirir. Son çağrıdan bu yana gelen mesajları döndürür.
            </div>
        </div>
    </div>

    <a class="back" href="/">← Ana menüye dön</a>
</div>
"""

# ---------- ROUTELAR ----------

@app.route("/", methods=["GET", "POST"])
def index():
    bump_stat("site_visits")
    error = None
    success = None

    if request.method == "POST":
        telegram = (request.form.get("telegram") or "").strip()
        reason = (request.form.get("reason") or "").strip()
        if not telegram or not reason:
            error = "Tüm alanları doldur."
        else:
            conn = db()
            conn.execute(
                "INSERT INTO requests (telegram, reason, status, created_at) VALUES (?, ?, 'pending', ?)",
                (telegram, reason, now_iso()),
            )
            conn.commit()
            conn.close()
            success = "İsteğin admin'e iletildi. Onaylandığında key burada görünecek."

    return render_template_string(INDEX_HTML, error=error, success=success)

@app.route("/key-login", methods=["GET", "POST"])
def key_login():
    bump_stat("site_visits")
    error = None

    if request.method == "POST":
        api_key = (request.form.get("api_key") or "").strip()
        conn = db()
        r = conn.execute(
            "SELECT * FROM requests WHERE api_key = ? AND status = 'accepted'",
            (api_key,),
        ).fetchone()
        conn.close()
        if r:
            bump_stat("key_logins")
            resp = make_response(redirect(url_for("dashboard")))
            resp.set_cookie("api_key", api_key, httponly=True, max_age=60 * 60 * 24 * 30)
            return resp
        error = "Geçersiz veya onaylanmamış key."

    return render_template_string(KEY_LOGIN_HTML, error=error)

@app.route("/dashboard")
def dashboard():
    api_key = request.cookies.get("api_key")
    if not api_key:
        return redirect(url_for("key_login"))
    conn = db()
    r = conn.execute(
        "SELECT * FROM requests WHERE api_key = ? AND status = 'accepted'",
        (api_key,),
    ).fetchone()
    conn.close()
    if not r:
        return redirect(url_for("key_login"))
    return render_template_string(DASHBOARD_HTML, api_key=api_key, host=request.host)

# ---------- API ENDPOINT ----------
@app.route("/messages", methods=["GET"])
def get_messages():
    global last_time, seen

    api_key = request.args.get("key") or request.cookies.get("api_key")
    if not api_key:
        return jsonify({"error": "api key gerekli"}), 401

    conn = db()
    valid = conn.execute(
        "SELECT id FROM requests WHERE api_key = ? AND status = 'accepted'",
        (api_key,),
    ).fetchone()
    conn.close()
    if not valid:
        return jsonify({"error": "geçersiz key"}), 403

    bump_stat("api_calls")

    with lock:
        rows = fetch_since(last_time)
        new_rows = []
        for row in reversed(rows):
            if row_key(row) not in seen:
                new_rows.append({
                    "time": row["time"],
                    "number": row["number"],
                    "cli": row["cli"],
                    "range": row["range"],
                })
        if rows:
            last_time = rows[0]["time"]
            seen = {row_key(row) for row in rows if row["time"] == last_time}

        return jsonify({"messages": new_rows, "last_time": last_time})

@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})

# ---------- ADMIN ----------
@app.route("/admin", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        pw = request.form.get("password") or ""
        if pw == ADMIN_PASSWORD:
            resp = make_response(redirect(url_for("admin_panel")))
            resp.set_cookie("admin_pw", pw, httponly=True, max_age=60 * 60 * 24 * 7)
            return resp
        return render_template_string(ADMIN_LOGIN_HTML, error="Yanlış şifre.")

    if check_admin():
        return redirect(url_for("admin_panel"))
    return render_template_string(ADMIN_LOGIN_HTML, error=None)

@app.route("/admin/panel")
@admin_required
def admin_panel():
    conn = db()
    pending = conn.execute(
        "SELECT * FROM requests WHERE status = 'pending' ORDER BY id DESC"
    ).fetchall()
    conn.close()
    return render_template_string(ADMIN_PANEL_HTML, pending=pending)

@app.route("/admin/logs")
@admin_required
def admin_logs():
    conn = db()
    logs = conn.execute("SELECT * FROM requests ORDER BY id DESC").fetchall()
    conn.close()
    return render_template_string(ADMIN_LOGS_HTML, logs=logs)

@app.route("/admin/stats")
@admin_required
def admin_stats():
    conn = db()
    stats = conn.execute("SELECT * FROM stats WHERE id = 1").fetchone()
    total_requests = conn.execute("SELECT COUNT(*) as c FROM requests").fetchone()["c"]
    accepted_keys = conn.execute("SELECT COUNT(*) as c FROM requests WHERE status = 'accepted'").fetchone()["c"]
    pending_count = conn.execute("SELECT COUNT(*) as c FROM requests WHERE status = 'pending'").fetchone()["c"]
    conn.close()
    return render_template_string(
        ADMIN_STATS_HTML,
        stats=stats,
        total_requests=total_requests,
        accepted_keys=accepted_keys,
        pending_count=pending_count,
    )

@app.route("/admin/keys")
@admin_required
def admin_keys():
    conn = db()
    keys = conn.execute(
        "SELECT * FROM requests WHERE status = 'accepted' ORDER BY id DESC"
    ).fetchall()
    conn.close()
    return render_template_string(ADMIN_KEYS_HTML, keys=keys)

@app.route("/admin/accept/<int:req_id>", methods=["POST"])
@admin_required
def admin_accept(req_id):
    conn = db()
    r = conn.execute("SELECT * FROM requests WHERE id = ?", (req_id,)).fetchone()
    if r and r["status"] == "pending":
        new_key = "yxce_" + secrets.token_urlsafe(24)
        conn.execute(
            "UPDATE requests SET status = 'accepted', api_key = ?, decided_at = ? WHERE id = ?",
            (new_key, now_iso(), req_id),
        )
        conn.commit()
    conn.close()
    return redirect(url_for("admin_panel"))

@app.route("/admin/reject/<int:req_id>", methods=["POST"])
@admin_required
def admin_reject(req_id):
    conn = db()
    conn.execute(
        "UPDATE requests SET status = 'rejected', decided_at = ? WHERE id = ?",
        (now_iso(), req_id),
    )
    conn.commit()
    conn.close()
    return redirect(url_for("admin_panel"))

@app.route("/admin/logout")
def admin_logout():
    resp = make_response(redirect(url_for("index")))
    resp.set_cookie("admin_pw", "", max_age=0)
    return resp

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
