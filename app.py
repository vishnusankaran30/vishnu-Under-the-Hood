"""Vishnu Sankaran portfolio: "Inside my computer".

A small Flask app that serves the one-page portfolio, a JSON content API,
the contact form (saved to PostgreSQL and emailed), the resume download,
the NEXUS AI chat proxy, and a simple admin panel.

Run locally:   python app.py          (needs DATABASE_URL in .env; run schema.sql once)
Production:    Vercel (app.py exposes `app`), or waitress-serve / gunicorn app:app
"""
import json
import os
import re
import secrets
import io
import smtplib
import sys
import time
from collections import defaultdict, deque
from datetime import datetime
from email.message import EmailMessage
from functools import wraps
from html import escape as html_escape
from pathlib import Path

import psycopg
import requests
from dotenv import load_dotenv
from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template,
                   request, send_file, send_from_directory, session, url_for)
from psycopg.rows import dict_row
from psycopg.types.json import Json
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")

DATA = BASE / "data"
CONTENT_DEFAULT = DATA / "content.default.json"   # read-only seed, bundled with the deploy
RESUME_NAME = "resume.pdf"                         # key of the resume row in the uploads table

app = Flask(__name__, static_folder="public/static", static_url_path="/static",
            template_folder="templates")
app.json.sort_keys = False   # keep the key order of the saved content (skills groups, etc.)
# Production = Vercel, or COOKIE_SECURE=1 in the env. There the secret key is mandatory and cookies are https-only.
IS_PROD = bool(os.getenv("VERCEL")) or os.getenv("COOKIE_SECURE", "0") == "1"
# Missing settings must not crash the function at import (Vercel then only shows an opaque 500):
# every request gets a plain-text message that names the missing variable instead.
CONFIG_ERRORS = []
if IS_PROD and not os.getenv("SECRET_KEY"):
    CONFIG_ERRORS.append("SECRET_KEY is not set (python -c \"import secrets; print(secrets.token_hex(32))\").")
if not os.getenv("DATABASE_URL"):
    CONFIG_ERRORS.append("DATABASE_URL is not set (Neon connection string with sslmode=require).")


@app.before_request
def config_check():
    if CONFIG_ERRORS:
        return ("Server is not configured. Add these in Vercel > Settings > Environment Variables, then redeploy:\n- "
                + "\n- ".join(CONFIG_ERRORS) + "\n", 500, {"Content-Type": "text/plain; charset=utf-8"})


app.config.update(
    SECRET_KEY=os.getenv("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=IS_PROD,
    MAX_CONTENT_LENGTH=int(4.4 * 1024 * 1024),   # Vercel rejects request bodies above 4.5 MB before Flask sees them
    PERMANENT_SESSION_LIFETIME=60 * 60 * 8,
)
if os.getenv("TRUST_PROXY", "0") == "1":
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
if not os.getenv("SECRET_KEY"):
    print("! SECRET_KEY is not set in .env: admin logins reset whenever the app restarts.")
BLOB_API = os.getenv("BLOB_API_URL", "https://blob.vercel-storage.com")

THEMES = ["burgundy", "espresso", "emerald", "olive", "graphite", "aubergine", "saffron", "rosewood", "lavender"]
MODES = ["dark", "light"]
IMAGE_SLOTS = {
    "hero": "Profile photo (desktop profile widget and About app; transparent PNG/WebP cut-out works best)",
    "avatar": "Round chat avatar (square image)",
    "wallpaper": "Desktop wallpaper (blurred behind the widgets)",
}

# ---------------------------------------------------------------- content
def default_content():
    return json.loads(CONTENT_DEFAULT.read_text(encoding="utf-8"))


def load_content():
    row = db().execute("SELECT data FROM site_content WHERE id = 1").fetchone()
    if row:
        return row["data"]
    data = default_content()   # first run: seed the table from the bundled default
    db().execute("INSERT INTO site_content(id, data) VALUES (1, %s) ON CONFLICT (id) DO NOTHING", (Json(data),))
    db().commit()
    return data


def save_content(data):
    """Save the content and keep a rolling backup of the last 15 versions."""
    conn = db()
    conn.execute("INSERT INTO content_backups(data) SELECT data FROM site_content WHERE id = 1")
    conn.execute("DELETE FROM content_backups WHERE id NOT IN "
                 "(SELECT id FROM content_backups ORDER BY id DESC LIMIT 15)")
    conn.execute("INSERT INTO site_content(id, data, updated_at) VALUES (1, %s, now()) "
                 "ON CONFLICT (id) DO UPDATE SET data = EXCLUDED.data, updated_at = now()", (Json(data),))
    conn.commit()


def ai_config():
    provider = (os.getenv("AI_PROVIDER") or "").strip().lower()
    key = (os.getenv("AI_API_KEY") or "").strip()
    if provider not in ("openai", "anthropic") or not key:
        return None
    model = os.getenv("AI_MODEL") or ("gpt-4o-mini" if provider == "openai" else "claude-3-5-haiku-latest")
    return {"provider": provider, "key": key, "model": model}

# ---------------------------------------------------------------- database
def db():
    """One PostgreSQL connection per request, closed in close_db()."""
    if "db" not in g:
        g.db = psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row)
    return g.db


_schema_ready = False


@app.before_request
def ensure_schema():
    """CREATE TABLE IF NOT EXISTS (schema.sql) once per server instance, on the first request."""
    global _schema_ready
    if _schema_ready or request.endpoint == "static":
        return
    db().execute((BASE / "schema.sql").read_text(encoding="utf-8"))
    db().commit()
    _schema_ready = True


@app.teardown_appcontext
def close_db(_):
    conn = g.pop("db", None)
    if conn is not None:
        try:
            conn.rollback()   # discard anything left uncommitted
        finally:
            conn.close()

# ---------------------------------------------------------------- rate limiting
_hits = defaultdict(deque)


def limited(bucket, limit, window):
    """True when this IP has used up `limit` calls in the last `window` seconds."""
    ip = client_ip()
    now = time.time()
    q = _hits[(bucket, ip)]
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= limit:
        return True
    q.append(now)
    return False


def client_ip():
    return request.remote_addr or "?"   # ProxyFix (TRUST_PROXY=1) already put the visitor's IP here


def login_blocked(limit=5, window=300):
    """5 login attempts per 5 minutes per IP, counted in Postgres so it holds across serverless instances."""
    conn, ip = db(), client_ip()
    conn.execute("DELETE FROM login_attempts WHERE at < now() - interval '1 day'")
    n = conn.execute("SELECT count(*) AS n FROM login_attempts WHERE ip = %s AND at > now() - make_interval(secs => %s)",
                     (ip, window)).fetchone()["n"]
    if n >= limit:
        conn.commit()
        return True
    conn.execute("INSERT INTO login_attempts(ip) VALUES (%s)", (ip,))
    conn.commit()
    return False

# ---------------------------------------------------------------- security headers
@app.after_request
def headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.path.startswith("/admin") or request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp

# ---------------------------------------------------------------- public site
@app.get("/")
def home():
    """Serve the page with the content, theme and image preloads already inlined, so the first paint is final
    (no wrong theme, no default text/images swapping to the real ones). Falls back to the plain file."""
    try:
        c = content_payload()
        page = (BASE / "site" / "index.html").read_text(encoding="utf-8")
        st = c.get("settings", {})
        pal = st.get("default_theme") if st.get("default_theme") in THEMES else "burgundy"
        mode = st.get("default_mode") if st.get("default_mode") in MODES else "dark"
        page = page.replace('data-pal="burgundy" data-mode="dark"', f'data-pal="{pal}" data-mode="{mode}"', 1)
        imgs = c.get("images", {})
        pre = "".join(f'<link rel="preload" as="image" href="{html_escape(imgs[k], quote=True)}" fetchpriority="high">'
                      for k in ("hero",) if isinstance(imgs.get(k), str) and imgs[k])
        blob = json.dumps(c, ensure_ascii=False).replace("</", "<\\/").replace("<!--", "<\\!--")
        page = page.replace("<!--PRELOAD-->", pre, 1).replace("<!--BOOT-->", f"<script>window.__C={blob}</script>", 1)
        return Response(page, mimetype="text/html", headers={"Cache-Control": "no-cache"})
    except Exception as e:
        app.logger.warning("Inline boot data failed (%s); serving the plain page", type(e).__name__)
        return send_from_directory(BASE / "site", "index.html", max_age=0)


def upload_exists(name):
    return db().execute("SELECT 1 FROM uploads WHERE name = %s", (name,)).fetchone() is not None


def put_upload(name, mime, blob):
    db().execute("INSERT INTO uploads(name, mime, data) VALUES (%s, %s, %s) "
                 "ON CONFLICT (name) DO UPDATE SET mime = EXCLUDED.mime, data = EXCLUDED.data, created_at = now()",
                 (name, mime, blob))
    db().commit()


def delete_upload(name):
    db().execute("DELETE FROM uploads WHERE name = %s", (name,))
    db().commit()


def blob_headers(extra=None):
    h = {"Authorization": "Bearer " + os.environ["BLOB_READ_WRITE_TOKEN"], "x-api-version": "7"}
    h.update(extra or {})
    return h


def store_file(name, mime, blob):
    """Save an upload. Vercel Blob when BLOB_READ_WRITE_TOKEN is set (returns its public URL), otherwise the uploads table."""
    if os.getenv("BLOB_READ_WRITE_TOKEN"):
        r = requests.put(f"{BLOB_API}/portfolio/{name}", data=blob, timeout=45,
                         headers=blob_headers({"x-content-type": mime, "x-add-random-suffix": "0", "x-allow-overwrite": "1"}))
        r.raise_for_status()
        return r.json()["url"]
    put_upload(name, mime, blob)
    return "/static/uploads/" + name


def remove_file(url):
    """Delete a file saved by store_file (best effort)."""
    if not url:
        return
    if url.startswith("https://"):
        if os.getenv("BLOB_READ_WRITE_TOKEN") and ".blob.vercel-storage.com" in url:
            try:
                requests.post(f"{BLOB_API}/delete", json={"urls": [url]}, headers=blob_headers(), timeout=20)
            except requests.RequestException as e:
                app.logger.warning("Blob delete failed: %s", type(e).__name__)
    elif url.startswith("/static/uploads/"):
        delete_upload(url.rsplit("/", 1)[1])


def has_resume():
    return bool(load_content().get("settings", {}).get("resume_url")) or upload_exists(RESUME_NAME)


@app.get("/static/uploads/<path:name>")
def uploaded_file(name):
    row = db().execute("SELECT mime, data FROM uploads WHERE name = %s", (name,)).fetchone()
    if not row:
        abort(404)
    return Response(bytes(row["data"]), mimetype=row["mime"], headers={"Cache-Control": "public, max-age=300"})


def content_payload():
    c = load_content()
    c.setdefault("settings", {})
    c["settings"]["has_resume"] = bool(c["settings"].get("resume_url")) or upload_exists(RESUME_NAME)
    c["settings"].pop("resume_url", None)   # visitors only need the flag; /resume does the redirect
    c["settings"]["ai_ready"] = bool(c["settings"].get("ai_enabled", True) and ai_config())
    return c


@app.get("/api/content")
def api_content():
    return jsonify(content_payload())


@app.get("/resume")
def resume():
    url = load_content().get("settings", {}).get("resume_url")
    if url:
        return redirect(url + ("&" if "?" in url else "?") + "download=1")   # Blob serves it as a download
    row = db().execute("SELECT data FROM uploads WHERE name = %s", (RESUME_NAME,)).fetchone()
    if not row:
        abort(404)
    p = load_content().get("profile", {})
    name = f"{p.get('first_name', '')}-{p.get('last_name', '')}-Resume.pdf".strip("-").replace(" ", "-")
    return send_file(io.BytesIO(bytes(row["data"])), mimetype="application/pdf", as_attachment=True, download_name=name or "Resume.pdf")


# ---- read-only slices of the public content (used by the Code app's API playground) ----
def read_api(fn):
    @wraps(fn)
    def wrap(*a, **k):
        if limited("read", 60, 60):
            return jsonify(error="Too many requests. Try again in a minute."), 429
        return fn(*a, **k)
    return wrap


@app.get("/api/profile", strict_slashes=False)
@read_api
def api_profile():
    c = load_content()
    return jsonify(profile=c.get("profile", {}), summary=c.get("summary", []), stats=c.get("stats", []))


def project_list():
    return [{"id": i + 1, **p} for i, p in enumerate(load_content().get("projects", []))]


@app.get("/api/projects", strict_slashes=False)
@read_api
def api_projects():
    return jsonify([{k: p.get(k) for k in ("id", "name", "tag", "summary", "tech")} for p in project_list()])


@app.get("/api/projects/<int:pid>", strict_slashes=False)
@read_api
def api_project(pid):
    items = project_list()
    if not 1 <= pid <= len(items):
        return jsonify(error="Project not found"), 404
    return jsonify(items[pid - 1])


@app.get("/api/skills", strict_slashes=False)
@read_api
def api_skills():
    return jsonify(load_content().get("skills", {}))


@app.get("/api/journey", strict_slashes=False)
@read_api
def api_journey():
    c = load_content()
    return jsonify(title=c.get("journey_title", ""), timeline=list(reversed(c.get("timeline", []))), duties=c.get("duties", []))


EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,24}$")


@app.post("/api/contact")
def api_contact():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()[:120]
    email = str(data.get("email", "")).strip()[:254]
    message = str(data.get("message", "")).strip()[:5000]
    # Bots: hidden "website" field filled, or form sent faster than a human can type.
    if data.get("website"):
        return jsonify(ok=True)
    errors = {}
    if len(name) < 2:
        errors["name"] = "Please enter your name."
    if not EMAIL_RE.match(email):
        errors["email"] = "Please enter a valid email."
    if len(message) < 10:
        errors["message"] = "Please write at least 10 characters."
    if errors:
        return jsonify(ok=False, errors=errors), 400
    try:
        elapsed = float(data.get("elapsed", 0))
    except (TypeError, ValueError):
        elapsed = 0
    if elapsed < 3000:
        return jsonify(ok=False, error="Please take a moment and try again."), 400
    if limited("contact", 3, 3600):
        return jsonify(ok=False, error="Too many messages from you. Please try again later."), 429
    # Save first so the message is never lost, then email synchronously (no background thread).
    mid = db().execute("INSERT INTO messages(name,email,message,ip,created_at) VALUES(%s,%s,%s,%s,%s) RETURNING id",
                       (name, email, message, client_ip(), datetime.now().isoformat(timespec="seconds"))).fetchone()["id"]
    db().commit()
    if send_mail(name, email, message):
        db().execute("UPDATE messages SET email_sent=1 WHERE id=%s", (mid,))
        db().commit()
    return jsonify(ok=True)


def send_mail(name, email, message):
    host, user, pw = os.getenv("SMTP_HOST"), os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD")
    if not (host and user and pw):
        return False
    to = os.getenv("CONTACT_TO") or load_content().get("profile", {}).get("email") or user
    port = int(os.getenv("SMTP_PORT", "587"))
    msg = EmailMessage()
    msg["Subject"] = f"Portfolio message from {name}"
    msg["From"] = user
    msg["To"] = to
    msg["Reply-To"] = email
    msg.set_content(f"Name: {name}\nEmail: {email}\n\n{message}\n\n— sent from your portfolio contact form")
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=15) as s:
                s.login(user, pw)
                s.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=15) as s:
                s.starttls()
                s.login(user, pw)
                s.send_message(msg)
        return True
    except Exception as e:  # message is still saved in the admin inbox
        app.logger.warning("Email not sent: %s", e)
        return False


def portfolio_facts(c):
    p = c.get("profile", {})
    lines = [
        f"Name: {p.get('first_name','')} {p.get('last_name','')}",
        f"Role: {p.get('role','')} at {p.get('company','')}",
        f"Location: {p.get('location','')} (native of {p.get('native','')})",
        f"Email: {p.get('email','')}",
        f"Status: {p.get('status','')}",
        "About: " + " ".join(p.get("about", [])),
        "Highlights: " + "; ".join(f"{a}: {b}" for a, b in c.get("summary", [])),
        "Daily work: " + " | ".join(c.get("duties", [])),
        "Skills: " + "; ".join(f"{k}: {', '.join(v)}" for k, v in c.get("skills", {}).items()),
        "Journey: " + " | ".join(f"{t.get('years')}: {t.get('title')}, {t.get('org')}" for t in c.get("timeline", [])),
    ]
    live, work = c.get("live_projects", []), c.get("projects", [])
    lines.append(f"Projects: {len(live) + len(work)} in total. {len(live)} live projects (personal, deployed, anyone can open them) "
                 f"and {len(work)} work projects at {p.get('company', '') or 'his company'} (not public, no links). There are no other projects.")
    for pr in live:
        lines.append(
            f"Live project {pr.get('name')} ({pr.get('tagline', '')}): {pr.get('summary', '')} "
            f"Highlights: {'; '.join(pr.get('highlights', []))}. Stack: {', '.join(pr.get('stack', []))}. "
            f"Live link: {pr.get('live') or 'none'}. GitHub: {pr.get('github') or 'not public'}. Hosted on: {pr.get('host', '')}."
            + (f" Note: {pr['demo_note']}" if pr.get("demo_note") else "")
            + (" Free hosting, so the first load can take up to a minute." if str(pr.get("host", "")).lower() in ("render", "streamlit cloud") else ""))
    for pr in work:
        lines.append(f"Work project {pr.get('name')} ({pr.get('tag')}, not public): {pr.get('summary')} Work: {' '.join(pr.get('did', []))} Tech: {', '.join(pr.get('tech', []))}")
    return "\n".join(lines)


@app.post("/api/chat")
def api_chat():
    c = load_content()
    cfg = ai_config()
    if not (cfg and c.get("settings", {}).get("ai_enabled", True)):
        return jsonify(fallback=True), 503
    if limited("chat", 20, 60):
        return jsonify(error="Slow down a little and try again in a minute."), 429
    data = request.get_json(silent=True) or {}
    q = str(data.get("message", "")).strip()[:600]
    if not q:
        return jsonify(error="Empty message."), 400
    history = []
    for h in (data.get("history") or [])[-8:]:
        role = "assistant" if h.get("role") == "assistant" else "user"
        history.append({"role": role, "content": str(h.get("content", ""))[:1200]})
    name = c.get("profile", {}).get("first_name", "the developer")
    system = (
        f"You are \"Ask {name}\", the AI assistant on {name}'s portfolio website. Visitors are mostly recruiters and HR. "
        f"Answer in 1-4 short sentences, friendly and professional, in the visitor's language. "
        f"Use ONLY the facts below. If something is not in the facts, say you don't know and suggest contacting {name} by email. "
        f"Never invent employers, numbers, dates, salaries, links or opinions. Only mention the projects listed in the facts.\n\nFACTS:\n{portfolio_facts(c)}"
    )
    try:
        if cfg["provider"] == "openai":
            r = requests.post("https://api.openai.com/v1/chat/completions", timeout=30,
                              headers={"Authorization": f"Bearer {cfg['key']}"},
                              json={"model": cfg["model"], "max_tokens": 350, "temperature": 0.3,
                                    "messages": [{"role": "system", "content": system}] + history + [{"role": "user", "content": q}]})
            r.raise_for_status()
            reply = r.json()["choices"][0]["message"]["content"]
        else:
            msgs = [m for m in history if m["content"]] + [{"role": "user", "content": q}]
            while msgs and msgs[0]["role"] != "user":
                msgs.pop(0)
            r = requests.post("https://api.anthropic.com/v1/messages", timeout=30,
                              headers={"x-api-key": cfg["key"], "anthropic-version": "2023-06-01"},
                              json={"model": cfg["model"], "max_tokens": 350, "system": system, "messages": msgs})
            r.raise_for_status()
            reply = "".join(b.get("text", "") for b in r.json().get("content", []))
        return jsonify(reply=reply.strip()[:2000])
    except Exception as e:
        app.logger.warning("AI chat failed: %s", e)
        return jsonify(fallback=True), 502

# ---------------------------------------------------------------- admin auth
class AdminNotConfigured(Exception):
    pass


@app.errorhandler(AdminNotConfigured)
def admin_not_configured(_):
    return ("<!doctype html><meta charset=utf-8><title>Admin not set up</title>"
            "<body style='font:16px system-ui;max-width:560px;margin:15vh auto;padding:0 20px'>"
            "<h1>Admin is not set up yet</h1><p><b>Set ADMIN_PASSWORD in Vercel env</b> "
            "(Settings &rarr; Environment Variables, optionally ADMIN_USERNAME too) and redeploy. "
            "The admin account is created from it on the next login attempt.</p></body>"), 500


def admin_record():
    row = db().execute("SELECT username, password_hash FROM admin_user WHERE id = 1").fetchone()
    if row:
        return row
    user = os.getenv("ADMIN_USERNAME", "admin")
    pw = os.getenv("ADMIN_PASSWORD")
    if not pw:
        raise AdminNotConfigured()
    rec = {"username": user, "password_hash": generate_password_hash(pw)}
    db().execute("INSERT INTO admin_user(id, username, password_hash) VALUES (1, %s, %s) ON CONFLICT (id) DO NOTHING",
                 (rec["username"], rec["password_hash"]))
    db().commit()
    return admin_record()


def set_admin_password(pw):
    admin_record()
    db().execute("UPDATE admin_user SET password_hash = %s WHERE id = 1", (generate_password_hash(pw),))
    db().commit()


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def check_csrf():
    if request.method == "POST" and request.path.startswith("/admin"):
        sent = request.form.get("csrf") or request.headers.get("X-CSRF-Token")
        if not sent or not secrets.compare_digest(sent, session.get("csrf", "")):
            abort(400, "Your session expired. Go back, refresh the page and try again.")


def login_required(fn):
    @wraps(fn)
    def wrap(*a, **k):
        if not session.get("admin"):
            return redirect(url_for("admin_login", next=request.path))
        return fn(*a, **k)
    return wrap


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        if login_blocked():
            flash("Too many attempts. Wait 5 minutes and try again.", "error")
            return render_template("admin/login.html"), 429
        rec = admin_record()
        u = request.form.get("username", "")
        p = request.form.get("password", "")
        if secrets.compare_digest(u, rec["username"]) and check_password_hash(rec["password_hash"], p):
            db().execute("DELETE FROM login_attempts WHERE ip = %s", (client_ip(),))
            db().commit()
            session.clear()
            session["admin"] = True
            session.permanent = True
            csrf_token()
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/admin") else url_for("admin_home"))
        flash("Wrong username or password.", "error")
    return render_template("admin/login.html")


@app.post("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))

# ---------------------------------------------------------------- admin pages
def lines(text):
    return [l.strip() for l in (text or "").splitlines() if l.strip()]


def flow_steps(v):
    """Flow is a flat list of steps; older content stored rows of steps, so flatten either shape."""
    out = []
    for x in v or []:
        out.extend(flow_steps(x) if isinstance(x, list) else [str(x).strip()])
    return [x for x in out if x]


def csv(text):
    return [x.strip() for x in (text or "").split(",") if x.strip()]


@app.get("/admin")
@login_required
def admin_home():
    c = load_content()
    unread = db().execute("SELECT COUNT(*) AS n FROM messages WHERE is_read=0").fetchone()["n"]
    total = db().execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"]
    return render_template("admin/home.html", c=c, unread=unread, total=total,
                           has_resume=has_resume(), ai=ai_config(),
                           smtp=bool(os.getenv("SMTP_HOST") and os.getenv("SMTP_USER") and os.getenv("SMTP_PASSWORD")))


@app.route("/admin/profile", methods=["GET", "POST"])
@login_required
def admin_profile():
    c = load_content()
    if request.method == "POST":
        f = request.form
        p = c.setdefault("profile", {})
        for k in ("first_name", "last_name", "role", "company", "location", "native", "email", "status", "tagline", "problem_line"):
            p[k] = f.get(k, "").strip()
        p["about"] = [x.strip() for x in f.get("about", "").split("\n\n") if x.strip()]
        c["summary"] = [[f.get(f"sum_l{i}", "").strip(), f.get(f"sum_v{i}", "").strip()] for i in range(4) if f.get(f"sum_l{i}", "").strip()]
        c["stats"] = [[f.get(f"st_l{i}", "").strip(), f.get(f"st_v{i}", "").strip()] for i in range(2) if f.get(f"st_l{i}", "").strip()]
        c["now"] = {"label": f.get("now_label", "").strip(), "title": f.get("now_title", "").strip(), "sub": f.get("now_sub", "").strip()}
        c["education_widget"] = {"title": f.get("edu_title", "").strip(), "sub": f.get("edu_sub", "").strip()}
        cf = c.setdefault("chat_facts", {})
        for k in ("php", "python", "why"):
            cf[k] = f.get(f"cf_{k}", "").strip()
        save_content(c)
        flash("Profile saved.", "ok")
        return redirect(url_for("admin_profile"))
    return render_template("admin/profile.html", c=c)


@app.get("/admin/projects")
@login_required
def admin_projects():
    return render_template("admin/projects.html", c=load_content())


@app.route("/admin/projects/<int:i>", methods=["GET", "POST"])
@app.route("/admin/projects/new", methods=["GET", "POST"], defaults={"i": -1})
@login_required
def admin_project_edit(i):
    c = load_content()
    projects = c.setdefault("projects", [])
    if i >= len(projects):
        abort(404)
    if request.method == "POST":
        f = request.form
        pr = {
            "name": f.get("name", "").strip(),
            "tag": f.get("tag", "").strip(),
            "summary": f.get("summary", "").strip(),
            "did": lines(f.get("did")),
            "tech": csv(f.get("tech")),
            "flow": [x.strip() for l in lines(f.get("flow")) for x in l.split("->") if x.strip()],
            "keywords": [k.lower() for k in csv(f.get("keywords"))],
        }
        if not pr["name"]:
            flash("Project name is required.", "error")
            return render_template("admin/project_edit.html", c=c, p=pr, i=i)
        if i < 0:
            projects.append(pr)
        else:
            projects[i] = pr
        save_content(c)
        flash("Project saved.", "ok")
        return redirect(url_for("admin_projects"))
    p = dict(projects[i]) if i >= 0 else {"name": "", "tag": "", "summary": "", "did": [], "tech": [], "flow": [], "keywords": []}
    p["flow"] = flow_steps(p.get("flow"))
    return render_template("admin/project_edit.html", c=c, p=p, i=i)


LIVE_BLANK = {"name": "", "tagline": "", "summary": "", "highlights": [], "stack": [], "live": "", "github": "", "demo_note": "", "host": "", "screenshots": []}


def shots(text):
    """One screenshot per line: "file.webp | Label" (label optional). Files live in static/img/projects/."""
    out = []
    for l in lines(text):
        src, _, label = l.partition("|")
        src = src.strip().split("/")[-1]
        if re.match(r"^[\w.-]+\.(webp|png|jpe?g)$", src, re.I):
            out.append({"src": src, "label": label.strip()})
    return out


def url_ok(u):
    return not u or bool(re.match(r"^https?://[^\s\"'<>]+$", u))


@app.route("/admin/live/<int:i>", methods=["GET", "POST"])
@app.route("/admin/live/new", methods=["GET", "POST"], defaults={"i": -1})
@login_required
def admin_live_edit(i):
    c = load_content()
    items = c.setdefault("live_projects", [])
    if i >= len(items):
        abort(404)
    if request.method == "POST":
        f = request.form
        pr = {
            "name": f.get("name", "").strip(),
            "tagline": f.get("tagline", "").strip(),
            "summary": f.get("summary", "").strip(),
            "highlights": lines(f.get("highlights")),
            "stack": csv(f.get("stack")),
            "live": f.get("live", "").strip(),
            "github": f.get("github", "").strip(),
            "demo_note": f.get("demo_note", "").strip(),
            "host": f.get("host", "").strip(),
            "screenshots": shots(f.get("screenshots")),
        }
        if not pr["demo_note"]:
            pr.pop("demo_note")
        err = "Project name is required." if not pr["name"] else (
            "Links must start with https:// (or http://)." if not (url_ok(pr["live"]) and url_ok(pr["github"])) else "")
        if err:
            flash(err, "error")
            return render_template("admin/live_edit.html", c=c, p={**LIVE_BLANK, **pr}, i=i)
        if i < 0:
            items.append(pr)
        else:
            items[i] = pr
        save_content(c)
        flash("Live project saved.", "ok")
        return redirect(url_for("admin_projects"))
    p = {**LIVE_BLANK, **items[i]} if i >= 0 else dict(LIVE_BLANK)
    return render_template("admin/live_edit.html", c=c, p=p, i=i)


@app.post("/admin/live/<int:i>/<action>")
@login_required
def admin_live_action(i, action):
    c = load_content()
    ps = c.get("live_projects", [])
    if not 0 <= i < len(ps):
        abort(404)
    if action == "delete":
        ps.pop(i)
        flash("Live project deleted.", "ok")
    elif action == "up" and i > 0:
        ps[i - 1], ps[i] = ps[i], ps[i - 1]
    elif action == "down" and i < len(ps) - 1:
        ps[i + 1], ps[i] = ps[i], ps[i + 1]
    save_content(c)
    return redirect(url_for("admin_projects"))


@app.post("/admin/projects/<int:i>/<action>")
@login_required
def admin_project_action(i, action):
    c = load_content()
    ps = c.get("projects", [])
    if not 0 <= i < len(ps):
        abort(404)
    if action == "delete":
        ps.pop(i)
        flash("Project deleted.", "ok")
    elif action == "up" and i > 0:
        ps[i - 1], ps[i] = ps[i], ps[i - 1]
    elif action == "down" and i < len(ps) - 1:
        ps[i + 1], ps[i] = ps[i], ps[i + 1]
    save_content(c)
    return redirect(url_for("admin_projects"))


@app.route("/admin/journey", methods=["GET", "POST"])
@login_required
def admin_journey():
    c = load_content()
    if request.method == "POST":
        f = request.form
        tl = []
        for k in range(int(f.get("count", 0)) + 1):
            if f.get(f"t_title{k}", "").strip() and not f.get(f"t_del{k}"):
                tl.append({"years": f.get(f"t_years{k}", "").strip(), "title": f.get(f"t_title{k}", "").strip(),
                           "org": f.get(f"t_org{k}", "").strip(), "image": f.get(f"t_image{k}", "").strip(),
                           "highlights": lines(f.get(f"t_hl{k}")), "tags": csv(f.get(f"t_tags{k}"))})
        c["timeline"] = tl
        c["journey_title"] = f.get("journey_title", "").strip()
        c["duties"] = lines(f.get("duties"))
        skills = {}
        for l in lines(f.get("skills")):
            if ":" in l:
                k, v = l.split(":", 1)
                if k.strip():
                    skills[k.strip()] = csv(v)
        c["skills"] = skills
        save_content(c)
        flash("Journey, daily work and skills saved.", "ok")
        return redirect(url_for("admin_journey"))
    return render_template("admin/journey.html", c=c, images=sorted(image_choices()))


def image_choices():
    out = set()
    for f in (BASE / "public" / "static" / "img").glob("*"):
        if f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
            out.add("/static/img/" + f.name)
    out.update(u for u in load_content().get("media_library", []) if isinstance(u, str))
    for r in db().execute("SELECT name FROM uploads").fetchall():
        if Path(r["name"]).suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
            out.add("/static/uploads/" + r["name"])
    return out


def sniff(data):
    if data.startswith(b"%PDF"):
        return "pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


@app.route("/admin/media", methods=["GET", "POST"])
@login_required
def admin_media():
    c = load_content()
    if request.method == "POST":
        kind = request.form.get("kind")
        file = request.files.get("file")
        if not file or not file.filename:
            flash("Choose a file first.", "error")
            return redirect(url_for("admin_media"))
        blob = file.read()
        typ = sniff(blob[:16])
        try:
            if kind == "resume":
                if typ != "pdf":
                    flash("The resume must be a PDF file.", "error")
                else:
                    old = c.get("settings", {}).get("resume_url", "")
                    url = store_file(f"resume-{secrets.token_hex(4)}.pdf" if os.getenv("BLOB_READ_WRITE_TOKEN") else RESUME_NAME,
                                     "application/pdf", blob)
                    c.setdefault("settings", {})["resume_url"] = url if url.startswith("https://") else ""
                    save_content(c)
                    if old:
                        remove_file(old)
                    flash("Resume uploaded. The download button now works.", "ok")
            elif kind in IMAGE_SLOTS or kind == "gallery":
                if typ not in ("jpg", "png", "webp"):
                    flash("Images must be JPG, PNG or WebP.", "error")
                else:
                    name = f"{kind}-{secrets.token_hex(4)}.{typ}"
                    url = store_file(name, {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}[typ], blob)
                    if url.startswith("https://"):
                        c.setdefault("media_library", []).append(url)
                    if kind in IMAGE_SLOTS:
                        old = c.setdefault("images", {}).get(kind, "")
                        c["images"][kind] = url
                        if old.startswith("https://") and old in c.get("media_library", []):
                            c["media_library"].remove(old)
                    save_content(c)
                    if kind in IMAGE_SLOTS and old.startswith(("/static/uploads/", "https://")) and old != url:
                        remove_file(old)
                    flash("Image uploaded.", "ok")
        except requests.RequestException as e:
            app.logger.warning("File storage failed: %s", type(e).__name__)
            flash("Could not save the file to storage. Check BLOB_READ_WRITE_TOKEN in the environment.", "error")
        return redirect(url_for("admin_media"))
    return render_template("admin/media.html", c=c, slots=IMAGE_SLOTS, has_resume=has_resume(),
                           uploads=sorted(x for x in image_choices() if x.startswith(("/static/uploads/", "https://"))))


@app.post("/admin/media/reset/<slot>")
@login_required
def admin_media_reset(slot):
    if slot not in IMAGE_SLOTS:
        abort(404)
    c = load_content()
    d = default_content()
    c.setdefault("images", {})[slot] = d["images"][slot]
    save_content(c)
    flash("Back to the original photo.", "ok")
    return redirect(url_for("admin_media"))


@app.post("/admin/media/resume/delete")
@login_required
def admin_resume_delete():
    c = load_content()
    old = c.get("settings", {}).pop("resume_url", "")
    if old:
        save_content(c)
        remove_file(old)
    delete_upload(RESUME_NAME)
    flash("Resume removed.", "ok")
    return redirect(url_for("admin_media"))


@app.route("/admin/settings", methods=["GET", "POST"])
@login_required
def admin_settings():
    c = load_content()
    s = c.setdefault("settings", {})
    if request.method == "POST" and request.form.get("form") == "site":
        f = request.form
        s["site_name"] = f.get("site_name", "").strip() or "portfolio"
        s["site_title"] = f.get("site_title", "").strip() or s["site_name"]
        s["default_theme"] = f.get("default_theme") if f.get("default_theme") in THEMES else "burgundy"
        s["default_mode"] = f.get("default_mode") if f.get("default_mode") in MODES else "dark"
        s["ai_enabled"] = f.get("ai_enabled") == "on"
        s["home_snippet"] = f.get("home_snippet", "").replace("\r\n", "\n").strip("\n")[:3000]
        save_content(c)
        flash("Settings saved.", "ok")
        return redirect(url_for("admin_settings"))
    if request.method == "POST" and request.form.get("form") == "password":
        rec = admin_record()
        if not check_password_hash(rec["password_hash"], request.form.get("current", "")):
            flash("Current password is wrong.", "error")
        elif len(request.form.get("new", "")) < 10:
            flash("New password must be at least 10 characters.", "error")
        elif request.form.get("new") != request.form.get("confirm"):
            flash("The two new passwords don't match.", "error")
        else:
            set_admin_password(request.form["new"])
            flash("Password changed.", "ok")
        return redirect(url_for("admin_settings"))
    return render_template("admin/settings.html", c=c, themes=THEMES, modes=MODES, ai=ai_config())


@app.get("/admin/messages")
@login_required
def admin_messages():
    rows = db().execute("SELECT * FROM messages ORDER BY id DESC").fetchall()
    return render_template("admin/messages.html", rows=rows)


@app.post("/admin/messages/<int:mid>/<action>")
@login_required
def admin_message_action(mid, action):
    if action == "read":
        db().execute("UPDATE messages SET is_read=1 WHERE id=%s", (mid,))
    elif action == "unread":
        db().execute("UPDATE messages SET is_read=0 WHERE id=%s", (mid,))
    elif action == "delete":
        db().execute("DELETE FROM messages WHERE id=%s", (mid,))
    db().commit()
    return redirect(url_for("admin_messages"))


@app.route("/admin/json", methods=["GET", "POST"])
@login_required
def admin_json():
    if request.method == "POST":
        if request.form.get("form") == "restore":
            save_content(default_content())
            flash("Content restored to the original version.", "ok")
            return redirect(url_for("admin_json"))
        try:
            data = json.loads(request.form.get("content", ""))
            if not isinstance(data, dict) or "profile" not in data or "projects" not in data:
                raise ValueError("JSON must be an object with at least 'profile' and 'projects'.")
            save_content(data)
            flash("Content saved.", "ok")
            return redirect(url_for("admin_json"))
        except ValueError as e:
            flash(f"Not saved: {e}", "error")
            return render_template("admin/json.html", text=request.form.get("content", "")), 400
    return render_template("admin/json.html", text=json.dumps(load_content(), ensure_ascii=False, indent=2))


@app.errorhandler(404)
def not_found(_):
    if request.path.startswith("/api/") or request.path == "/resume":
        return jsonify(error="Not found"), 404
    return redirect("/")


@app.errorhandler(413)
def too_big(_):
    flash("That file is too big. The limit is about 4 MB (Vercel does not accept bigger uploads).", "error")
    return redirect(request.referrer or url_for("admin_media"))


def cli():
    if len(sys.argv) > 1 and sys.argv[1] == "set-password":
        import getpass
        pw = getpass.getpass("New admin password (min 10 characters): ")
        if len(pw) < 10:
            sys.exit("Too short.")
        with app.app_context():
            set_admin_password(pw)
        print("Password updated.")
        return True
    return False


if __name__ == "__main__":
    if not cli():
        port = int(os.getenv("PORT", "5000"))
        print(f"\n  Portfolio:  http://127.0.0.1:{port}\n  Admin:      http://127.0.0.1:{port}/admin\n")
        if os.getenv("FLASK_DEBUG") == "1":
            print("Registered routes:")
            for r in sorted(app.url_map.iter_rules(), key=lambda r: r.rule):
                print(f"  {','.join(sorted(r.methods - {'HEAD', 'OPTIONS'})):<10} {r.rule}")
        app.run(host="127.0.0.1", port=port, debug=os.getenv("FLASK_DEBUG") == "1")
