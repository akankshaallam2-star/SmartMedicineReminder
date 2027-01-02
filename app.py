import base64
from datetime import datetime
from functools import wraps
import json
import os
import sqlite3
import tempfile
import threading
import time
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from flask import (
    Flask,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from pywebpush import WebPushException, webpush
except ImportError:
    WebPushException = Exception
    webpush = None

try:
    from push_service import (
        current_ist_hhmm as _ps_current_ist_hhmm,
        get_vapid_config as _ps_get_vapid_config,
        send_push_to_subscription as _ps_send_push_to_subscription,
    )
except Exception:
    _ps_current_ist_hhmm = None
    _ps_get_vapid_config = None
    _ps_send_push_to_subscription = None

APP_TZ = ZoneInfo("Asia/Kolkata")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret")

DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(app.root_path, "reminder.db"))

VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
VAPID_PRIVATE_KEY_FILE = os.environ.get("VAPID_PRIVATE_KEY_FILE", "").strip()
VAPID_CLAIM_EMAIL = (
    os.environ.get("VAPID_CLAIM_EMAIL", "").strip()
    or os.environ.get("VAPID_CLAIMS_EMAIL", "mailto:admin@example.com").strip()
)

SENT_REMINDERS = set()
_SCHEDULER_STARTED = False
_SCHEDULER_LOCK = threading.Lock()


def now_ist():
    return datetime.now(APP_TZ)


def current_hhmm_ist():
    if _ps_current_ist_hhmm:
        try:
            return _ps_current_ist_hhmm()
        except Exception:
            pass
    return now_ist().strftime("%H:%M")


def open_db_connection():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def get_db():
    if "db" not in g:
        g.db = open_db_connection()
    return g.db


@app.teardown_appcontext
def close_db(exception):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db_dir = os.path.dirname(DB_PATH)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = open_db_connection()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS medicines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            time TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT 'After Food',
            status TEXT NOT NULL DEFAULT 'pending',
            created_on TEXT NOT NULL,
            taken_at TEXT DEFAULT NULL,
            miss_reason TEXT DEFAULT NULL,
            meal_logged_at TEXT DEFAULT NULL
        )
        """
    )
    for col_sql in (
        "ALTER TABLE medicines ADD COLUMN miss_reason TEXT DEFAULT NULL",
        "ALTER TABLE medicines ADD COLUMN meal_logged_at TEXT DEFAULT NULL",
    ):
        try:
            conn.execute(col_sql)
        except Exception:
            pass

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            endpoint TEXT UNIQUE NOT NULL,
            subscription_json TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.commit()
    conn.close()


init_db()


def get_user_subscriptions(user_id):
    conn = open_db_connection()
    try:
        rows = conn.execute(
            "SELECT id, endpoint, subscription_json FROM push_subscriptions WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        result = []
        for r in rows:
            try:
                sub = json.loads(r["subscription_json"])
                result.append((r["id"], sub))
            except Exception:
                pass
        return result
    finally:
        conn.close()


def delete_subscription_ids(sub_ids):
    if not sub_ids:
        return
    conn = open_db_connection()
    try:
        placeholders = ",".join("?" for _ in sub_ids)
        conn.execute(f"DELETE FROM push_subscriptions WHERE id IN ({placeholders})", sub_ids)
        conn.commit()
    finally:
        conn.close()


@app.before_request
def load_current_user():
    user_id = session.get("user_id")
    g.user = None
    if user_id:
        row = get_db().execute("SELECT id, email FROM users WHERE id = ?", (user_id,)).fetchone()
        if row:
            g.user = dict(row)


def login_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not g.user:
            return redirect(url_for("login", next=request.path))
        return view_func(*args, **kwargs)

    return wrapped


COLORFUL_PAGE_STYLE = """
<style>
  :root {
    --bg-grad: linear-gradient(135deg, #eef2ff 0%, #fdf2f8 48%, #ecfeff 100%);
  }
  body {
    font-family: system-ui, -apple-system, Arial, sans-serif;
    min-height: 100vh;
    margin: 0;
    padding: 36px 16px;
    box-sizing: border-box;
    background: var(--bg-grad);
    color: #0f172a;
    display: flex;
    justify-content: center;
    align-items: flex-start;
  }
  .panel {
    width: 100%;
    max-width: 500px;
    background: rgba(255, 255, 255, 0.94);
    border: 1px solid #e2e8f0;
    border-radius: 20px;
    overflow: hidden;
    box-shadow: 0 16px 38px rgba(79, 70, 229, 0.14);
  }
  .banner {
    background: linear-gradient(120deg, #4f46e5 0%, #7c3aed 52%, #ec4899 100%);
    color: #fff;
    padding: 22px 24px;
  }
  .banner h2 {
    margin: 0;
    font-size: 24px;
    letter-spacing: -0.02em;
  }
  .banner p {
    margin: 6px 0 0;
    font-size: 13px;
    color: rgba(255, 255, 255, 0.9);
  }
  .content {
    padding: 22px 24px 26px;
  }
  label.field {
    display: block;
    margin-top: 14px;
    font-weight: 700;
    font-size: 14px;
    color: #1e293b;
  }
  label.field:first-child {
    margin-top: 0;
  }
  input[type=text], input[type=password], input[type=time] {
    width: 100%;
    padding: 12px 14px;
    margin-top: 6px;
    box-sizing: border-box;
    border-radius: 12px;
    border: 1.5px solid #cbd5e1;
    background: #f8fafc;
    font-size: 15px;
    color: #0f172a;
    transition: border-color 0.15s ease, box-shadow 0.15s ease, background 0.15s ease;
  }
  input:focus {
    outline: none;
    background: #fff;
    border-color: #7c3aed;
    box-shadow: 0 0 0 4px rgba(124, 58, 237, 0.14);
  }
  .food-group {
    display: flex;
    gap: 12px;
    margin-top: 8px;
  }
  .food-option {
    flex: 1;
    display: flex;
    align-items: center;
    gap: 9px;
    padding: 12px 14px;
    border: 1.5px solid #cbd5e1;
    border-radius: 12px;
    cursor: pointer;
    font-weight: 600;
    font-size: 14px;
    background: linear-gradient(135deg, #f8fafc, #eef2ff);
    transition: border-color 0.15s ease, transform 0.12s ease;
  }
  .food-option:hover {
    border-color: #7c3aed;
    transform: translateY(-1px);
  }
  .food-option input[type=radio] {
    accent-color: #7c3aed;
    width: 17px;
    height: 17px;
    margin: 0;
  }
  button.primary-btn {
    margin-top: 22px;
    width: 100%;
    padding: 13px 16px;
    border: 0;
    border-radius: 12px;
    background: linear-gradient(120deg, #4f46e5 0%, #7c3aed 55%, #ec4899 100%);
    color: #fff;
    font-size: 15px;
    font-weight: 700;
    cursor: pointer;
    box-shadow: 0 8px 20px rgba(124, 58, 237, 0.28);
    transition: transform 0.12s ease, filter 0.12s ease;
  }
  button.primary-btn:hover {
    transform: translateY(-1px);
    filter: brightness(1.04);
  }
  .flash {
    background: linear-gradient(90deg, #fef3c7, #fde68a);
    color: #78350f;
    border-left: 5px solid #f59e0b;
    padding: 11px 14px;
    border-radius: 10px;
    margin-bottom: 16px;
    font-weight: 600;
    font-size: 14px;
  }
  .hidden-hook { display: none !important; }
</style>
"""


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect("/dashboard")

    if request.method == "POST":
        username = (request.form.get("email") or request.form.get("username") or "").strip().lower()
        password = request.form.get("password") or ""

        if not username or not password:
            flash("Please enter your name and password.")
            return redirect(url_for("login"))

        db = get_db()
        user = db.execute("SELECT * FROM users WHERE email = ?", (username,)).fetchone()

        if user:
            if not check_password_hash(user["password_hash"], password):
                flash("Wrong password for this name.")
                return redirect(url_for("login"))
            user_id = user["id"]
        else:
            pw_hash = generate_password_hash(password)
            cur = db.execute(
                "INSERT INTO users (email, password_hash) VALUES (?, ?)",
                (username, pw_hash),
            )
            db.commit()
            user_id = cur.lastrowid

        session.clear()
        session["user_id"] = user_id

        next_url = request.args.get("next") or "/dashboard"
        if not next_url.startswith("/"):
            next_url = "/dashboard"
        return redirect(next_url)

    flash_html = "".join(f'<div class="flash">{msg}</div>' for msg in request.args.getlist("msg"))
    return f"""
    <!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Login</title>
      {COLORFUL_PAGE_STYLE}
    </head>
    <body>
      <div class="panel">
        <div class="banner">
          <h2>💊 Medicine Reminder</h2>
          <p>Sign in with your name and password</p>
        </div>
        <div class="content">
          {flash_html}
          <form method="post">
            <label class="field">Name
              <input type="text" name="email" required placeholder="Enter your name">
            </label>
            <label class="field">Password
              <input type="password" name="password" required placeholder="Enter password">
            </label>
            <button type="submit" class="primary-btn">Login</button>
          </form>
        </div>
      </div>
    </body>
    </html>
    """


@app.route("/register", methods=["GET", "POST"])
def register():
    return redirect("/login")


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")


@app.route("/")
def index():
    target = "/dashboard" if g.user else "/login"
    label = "Go to Dashboard →" if g.user else "Get Started →"
    return f"""
    <!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Welcome • Medicine Reminder</title>
      <style>
        body {{
          margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 20px;
          font-family: system-ui, -apple-system, Arial, sans-serif;
          background: linear-gradient(135deg, #eef2ff 0%, #fdf2f8 50%, #f5f3ff 100%);
          color: #0f172a;
        }}
        .box {{
          max-width: 480px; width: 100%; background: #fff; border-radius: 24px;
          overflow: hidden; box-shadow: 0 20px 48px rgba(79, 70, 229, 0.16); text-align: center;
        }}
        .top {{
          background: linear-gradient(120deg, #4f46e5 0%, #7c3aed 52%, #ec4899 100%);
          color: #fff; padding: 32px 24px;
        }}
        .top h1 {{ margin: 0; font-size: 26px; }}
        .top p {{ margin: 8px 0 0; opacity: 0.94; font-size: 14px; }}
        .content {{ padding: 26px 24px 30px; }}
        .cta {{
          display: inline-block; padding: 13px 26px; border-radius: 14px;
          background: linear-gradient(120deg, #4f46e5, #7c3aed, #ec4899);
          color: #fff; text-decoration: none; font-weight: 700; font-size: 15px;
        }}
      </style>
    </head>
    <body>
      <div class="box">
        <div class="top">
          <h1>💊 Medicine Reminder</h1>
          <p>Smart daily reminders, meal-linked timing, miss reasons &amp; doctor report</p>
        </div>
        <div class="content">
          <a class="cta" href="{target}">{label}</a>
        </div>
      </div>
    </body>
    </html>
    """


@app.route("/dashboard")
@login_required
def dashboard():
    uid = g.user["id"]
    rows = get_db().execute(
        """
        SELECT id, name, time, notes, status, created_on, miss_reason, meal_logged_at
        FROM medicines
        WHERE user_id = ?
        ORDER BY id DESC
        """,
        (uid,),
    ).fetchall()
    medicines = [dict(r) for r in rows]
    return render_template(
        "dashboard.html",
        today=now_ist().strftime("%Y-%m-%d"),
        medicines=medicines,
        user=g.user,
    )


def _handle_add_medicine():
    uid = g.user["id"]

    if request.method == "POST":
        name = (request.form.get("name") or request.form.get("medicine_name") or "").strip()
        time_str = (request.form.get("time") or request.form.get("reminder_time") or "").strip()
        food_timing = (request.form.get("food_timing") or request.form.get("notes") or "After Food").strip()
        if food_timing.lower() in ("before", "before_food", "before food"):
            food_timing = "Before Food"
        else:
            food_timing = "After Food"

        send_now = request.form.get("send_now") in ("1", "true", "on", "yes")

        if not name:
            flash("Please enter a medicine name.")
            return redirect("/add-medicine")

        today_str = now_ist().strftime("%Y-%m-%d")
        db = get_db()
        cur = db.execute(
            """
            INSERT INTO medicines (user_id, name, time, notes, status, created_on)
            VALUES (?, ?, ?, ?, 'pending', ?)
            """,
            (uid, name, time_str, food_timing, today_str),
        )
        db.commit()
        med_id = cur.lastrowid

        if send_now and get_user_subscriptions(uid):
            try:
                body = f"Time to take {name} ({food_timing})"
                send_push_to_user(
                    uid,
                    title="Medicine Reminder",
                    body=body,
                    url="/dashboard",
                    medicine_id=med_id,
                )
            except Exception:
                pass

        flash("Medicine reminder saved!")
        return redirect("/dashboard")

    return f"""
    <!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Add Medicine</title>
      {COLORFUL_PAGE_STYLE}
    </head>
    <body>
      <div class="panel">
        <div class="banner">
          <h2>➕ Add Medicine</h2>
          <p>Schedule your reminder time and food timing</p>
        </div>
        <div class="content">
          <form method="post">
            <label class="field">Medicine Name
              <input type="text" name="name" required placeholder="e.g. Dolo 650">
            </label>
            <label class="field">Reminder Time
              <input type="time" name="time" required>
            </label>
            <label class="field">Food Timing</label>
            <div class="food-group">
              <label class="food-option">
                <input type="radio" name="food_timing" value="Before Food" required> 🍽️ Before Food
              </label>
              <label class="food-option">
                <input type="radio" name="food_timing" value="After Food" checked required> ✅ After Food
              </label>
            </div>

            <label class="hidden-hook" aria-hidden="true">
              <input type="checkbox" name="send_now" value="1" checked> Send test notification now
            </label>

            <button type="submit" class="primary-btn">Save Medicine</button>
          </form>

          <p class="hidden-hook" aria-hidden="true"><a href="/dashboard">Back to Dashboard</a></p>
        </div>
      </div>
    </body>
    </html>
    """


@app.route("/add-medicine", methods=["GET", "POST"])
@login_required
def add_medicine():
    return _handle_add_medicine()


@app.route("/add_medicine", methods=["GET", "POST"])
@app.route("/add", methods=["GET", "POST"])
@login_required
def add_medicine_legacy():
    return _handle_add_medicine()


@app.route("/api/medicines/<int:med_id>/status", methods=["POST"])
@login_required
def update_medicine_status(med_id):
    uid = g.user["id"]
    payload = request.get_json(silent=True) or {}
    status = (payload.get("status") or "").strip().lower()

    if status not in ("pending", "taken", "not_taken"):
        return jsonify({"error": "Invalid status"}), 400

    db = get_db()
    row = db.execute("SELECT id FROM medicines WHERE id = ? AND user_id = ?", (med_id, uid)).fetchone()
    if not row:
        return jsonify({"error": "Medicine not found"}), 404

    taken_at = now_ist().strftime("%Y-%m-%d %H:%M:%S") if status == "taken" else None
    if status == "taken":
        db.execute(
            "UPDATE medicines SET status = ?, taken_at = ?, miss_reason = NULL WHERE id = ? AND user_id = ?",
            (status, taken_at, med_id, uid),
        )
    else:
        db.execute(
            "UPDATE medicines SET status = ?, taken_at = ? WHERE id = ? AND user_id = ?",
            (status, taken_at, med_id, uid),
        )
    db.commit()
    return jsonify({"id": med_id, "status": status})


@app.route("/api/medicines/<int:med_id>/miss-reason", methods=["POST"])
@login_required
def set_miss_reason(med_id):
    uid = g.user["id"]
    payload = request.get_json(silent=True) or {}
    reason = (payload.get("reason") or "").strip()[:120]
    if not reason:
        return jsonify({"error": "Reason required"}), 400

    db = get_db()
    row = db.execute("SELECT id FROM medicines WHERE id = ? AND user_id = ?", (med_id, uid)).fetchone()
    if not row:
        return jsonify({"error": "Medicine not found"}), 404

    db.execute(
        "UPDATE medicines SET status = 'not_taken', miss_reason = ? WHERE id = ? AND user_id = ?",
        (reason, med_id, uid),
    )
    db.commit()

    replies = {
        "I ran out": "Stock low — please buy more tablets soon.",
        "Forgot": "No worries! We'll keep your reminders active.",
        "Side effects": "Noted for your doctor report.",
        "Asleep": "Try enabling a slightly earlier or louder reminder.",
    }
    return jsonify({"ok": True, "reason": reason, "reply": replies.get(reason, "Reason saved.")})


@app.route("/api/medicines/<int:med_id>/meal-logged", methods=["POST"])
@login_required
def log_meal_time(med_id):
    uid = g.user["id"]
    db = get_db()
    row = db.execute("SELECT id FROM medicines WHERE id = ? AND user_id = ?", (med_id, uid)).fetchone()
    if not row:
        return jsonify({"error": "Medicine not found"}), 404

    logged_at = now_ist().strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        "UPDATE medicines SET meal_logged_at = ?, status = 'pending' WHERE id = ? AND user_id = ?",
        (logged_at, med_id, uid),
    )
    db.commit()
    return jsonify({"ok": True, "meal_logged_at": logged_at, "delay_minutes": 30})


@app.route("/doctor-report")
@login_required
def doctor_report():
    uid = g.user["id"]
    rows = get_db().execute(
        """
        SELECT name, time, notes, status, created_on, taken_at, miss_reason
        FROM medicines
        WHERE user_id = ?
        ORDER BY id DESC
        """,
        (uid,),
    ).fetchall()
    meds = [dict(r) for r in rows]

    total = len(meds)
    taken = sum(1 for m in meds if m["status"] == "taken")
    missed = sum(1 for m in meds if m["status"] != "taken")
    adherence = round((taken / total) * 100) if total else 0

    reason_counts = {}
    for m in meds:
        if m["status"] != "taken" and m.get("miss_reason"):
            r = m["miss_reason"]
            reason_counts[r] = reason_counts.get(r, 0) + 1

    sorted_reasons = sorted(reason_counts.items(), key=lambda x: x[1], reverse=True)
    reason_rows_html = "".join(
        f"<li><strong>{r}</strong>: {c}</li>" for r, c in sorted_reasons
    ) or "<li>No missed reasons recorded yet.</li>"

    med_rows_html = "".join(
        f"<tr><td>{m['name']}</td><td>{m['time'] or '-'}</td><td>{m['notes']}</td>"
        f"<td>{m['status']}</td><td>{m.get('miss_reason') or '-'}</td></tr>"
        for m in meds
    ) or "<tr><td colspan='5'>No records yet.</td></tr>"

    return f"""
    <!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Doctor Report</title>
      <style>
        body {{ font-family: system-ui, sans-serif; margin: 0; padding: 24px; background: #f5f3ff; color: #0f172a; }}
        .card {{ max-width: 820px; margin: 0 auto; background: #fff; border-radius: 20px; overflow: hidden; box-shadow: 0 16px 40px rgba(79,70,229,.12); }}
        .head {{ background: linear-gradient(120deg,#4f46e5,#7c3aed,#ec4899); color: #fff; padding: 22px 24px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }}
        .body {{ padding: 24px; }}
        .stats {{ display: grid; grid-template-columns: repeat(4,1fr); gap: 12px; margin-bottom: 20px; }}
        .stat {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 14px; padding: 14px; text-align: center; }}
        .stat strong {{ display: block; font-size: 24px; color: #4f46e5; }}
        table {{ width: 100%; border-collapse: collapse; margin-top: 14px; font-size: 14px; }}
        th, td {{ border-bottom: 1px solid #e2e8f0; padding: 10px; text-align: left; }}
        .btn {{ background: #fff; color: #4f46e5; border: 0; padding: 9px 14px; border-radius: 10px; font-weight: 700; cursor: pointer; text-decoration: none; }}
        @media print {{ .no-print {{ display: none; }} body {{ background: #fff; padding: 0; }} }}
      </style>
    </head>
    <body>
      <div class="card">
        <div class="head">
          <div>
            <h2 style="margin:0;">🩺 Doctor Adherence Report</h2>
            <div style="font-size:13px;opacity:.92;">Patient: {g.user['email']} • Generated: {now_ist().strftime('%Y-%m-%d %H:%M IST')}</div>
          </div>
          <div class="no-print" style="display:flex;gap:8px;">
            <button class="btn" onclick="window.print()">Print / PDF</button>
            <a class="btn" href="/dashboard">← Dashboard</a>
          </div>
        </div>
        <div class="body">
          <div class="stats">
            <div class="stat"><strong>{total}</strong>Total Doses</div>
            <div class="stat"><strong>{taken}</strong>Taken</div>
            <div class="stat"><strong>{missed}</strong>Missed</div>
            <div class="stat"><strong>{adherence}%</strong>Adherence</div>
          </div>
          <h3>Missed Reasons Summary</h3>
          <ul>{reason_rows_html}</ul>
          <h3>Dose Log</h3>
          <table>
            <thead><tr><th>Medicine</th><th>Time</th><th>Food</th><th>Status</th><th>Reason</th></tr></thead>
            <tbody>{med_rows_html}</tbody>
          </table>
        </div>
      </div>
    </body>
    </html>
    """


@app.route("/api/medicines/<int:med_id>/delete", methods=["POST"])
@login_required
def delete_medicine(med_id):
    uid = g.user["id"]
    db = get_db()
    cur = db.execute("DELETE FROM medicines WHERE id = ? AND user_id = ?", (med_id, uid))
    db.commit()
    if cur.rowcount == 0:
        return jsonify({"error": "Medicine not found"}), 404

    stale_keys = [k for k in SENT_REMINDERS if k[1] == uid and k[2] == med_id]
    for k in stale_keys:
        SENT_REMINDERS.discard(k)

    return jsonify({"deleted": med_id})


@app.route("/api/medicines/pending")
@login_required
def pending_medicines():
    uid = g.user["id"]
    rows = get_db().execute(
        "SELECT id, name, time, notes, status, created_on FROM medicines WHERE user_id = ? AND status != 'taken'",
        (uid,),
    ).fetchall()
    return jsonify({"pending": [dict(r) for r in rows]})


@app.route("/service-worker.js")
def service_worker():
    response = send_from_directory("static", "service-worker.js", mimetype="application/javascript")
    response.headers["Service-Worker-Allowed"] = "/"
    return response


@app.route("/manifest.json")
def manifest():
    return send_from_directory("static", "manifest.json", mimetype="application/manifest+json")


@app.route("/vapid-public-key")
@app.route("/api/vapid-public-key")
def vapid_public_key():
    pub_key = VAPID_PUBLIC_KEY
    if not pub_key and _ps_get_vapid_config:
        try:
            pub_key, _, _ = _ps_get_vapid_config()
        except Exception:
            pub_key = ""
    if not pub_key:
        return jsonify({"error": "VAPID_PUBLIC_KEY missing"}), 500
    return jsonify({"publicKey": pub_key})


@app.route("/subscribe", methods=["POST"])
@app.route("/api/save-subscription", methods=["POST"])
@login_required
def subscribe():
    data = request.get_json(silent=True) or {}
    endpoint = data.get("endpoint")
    if not endpoint:
        return jsonify({"error": "Invalid subscription"}), 400

    uid = g.user["id"]
    sub_json = json.dumps(data)
    db = get_db()
    existing = db.execute("SELECT id FROM push_subscriptions WHERE endpoint = ?", (endpoint,)).fetchone()
    if existing:
        db.execute(
            "UPDATE push_subscriptions SET user_id = ?, subscription_json = ? WHERE id = ?",
            (uid, sub_json, existing["id"]),
        )
    else:
        db.execute(
            "INSERT INTO push_subscriptions (user_id, endpoint, subscription_json) VALUES (?, ?, ?)",
            (uid, endpoint, sub_json),
        )
    db.commit()
    return jsonify({"status": "subscribed", "ok": True}), 201


@app.route("/reset-push", methods=["GET", "POST"])
@login_required
def reset_push():
    uid = g.user["id"]
    db = get_db()
    deleted = db.execute("DELETE FROM push_subscriptions WHERE user_id = ?", (uid,)).rowcount
    db.commit()
    return jsonify({"status": "cleared", "deleted": deleted})


@app.route("/api/push-status")
@login_required
def push_status():
    uid = g.user["id"]
    subs = get_user_subscriptions(uid)
    return jsonify(
        {
            "user_id": uid,
            "subscriptions_count": len(subs),
            "now_ist": current_hhmm_ist(),
            "push_service_loaded": bool(_ps_send_push_to_subscription),
            "vapid_public_key_set": bool(VAPID_PUBLIC_KEY),
            "vapid_private_key_set": bool(VAPID_PRIVATE_KEY or VAPID_PRIVATE_KEY_FILE),
        }
    )


def _resolve_vapid_private_key():
    secret_path = os.environ.get("VAPID_PRIVATE_KEY_FILE", "").strip() or VAPID_PRIVATE_KEY_FILE
    if secret_path and os.path.exists(secret_path):
        with open(secret_path, "rb") as f:
            pem_bytes = f.read()
        key = load_pem_private_key(pem_bytes, password=None)
        clean_pem = key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        tmp = tempfile.NamedTemporaryFile(mode="wb", suffix=".pem", delete=False)
        tmp.write(clean_pem)
        tmp.close()
        return tmp.name, True

    raw_key = os.environ.get("VAPID_PRIVATE_KEY", "").strip() or VAPID_PRIVATE_KEY
    cleaned = (raw_key or "").strip().strip('"').strip("'")
    if not cleaned:
        raise ValueError("VAPID_PRIVATE_KEY_FILE or VAPID_PRIVATE_KEY is missing")

    text = cleaned.replace("\\r", "").replace("\\n", "\n").replace("\r", "").strip()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    if lines and lines[0].startswith("-----BEGIN") and lines[-1].startswith("-----END"):
        header, footer = lines[0], lines[-1]
        body = "".join(lines[1:-1]).replace(" ", "")
        wrapped = "\n".join(body[i : i + 64] for i in range(0, len(body), 64))
        pem_text = f"{header}\n{wrapped}\n{footer}\n"
    else:
        pem_text = "\n".join(lines) + "\n"

    try:
        key = load_pem_private_key(pem_text.encode("utf-8"), password=None)
    except Exception as exc:
        body_str = "".join(lines[1:-1]) if len(lines) >= 3 else ""
        if not body_str and len(lines) == 1:
            padded = lines[0] + "=" * (-len(lines[0]) % 4)
            try:
                raw_bytes = base64.urlsafe_b64decode(padded.encode("utf-8"))
                if len(raw_bytes) == 32:
                    key = ec.derive_private_key(int.from_bytes(raw_bytes, "big"), ec.SECP256R1())
                else:
                    raise ValueError(f"Unexpected raw key length: {len(raw_bytes)}")
            except Exception as raw_exc:
                raise ValueError(f"PEM/raw key check failed: {raw_exc}") from raw_exc
        else:
            raise ValueError(
                f"PEM check failed (lines={len(lines)}, body_len={len(body_str)}): {exc}"
            ) from exc

    clean_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    tmp = tempfile.NamedTemporaryFile(mode="wb", suffix=".pem", delete=False)
    tmp.write(clean_pem)
    tmp.close()
    return tmp.name, True


def send_push_to_user(user_id, title, body, url="/dashboard", medicine_id=None):
    subs = get_user_subscriptions(user_id)
    if not subs:
        return []

    payload_obj = {"title": title, "body": body, "url": url}
    if medicine_id is not None:
        payload_obj["medicine_id"] = medicine_id
        payload_obj["tag"] = f"med-{medicine_id}"
    payload = json.dumps(payload_obj)

    stale_ids = []
    errors = []
    sent_count = 0

    if _ps_send_push_to_subscription:
        used_push_service = False
        for sub_id, sub in subs:
            try:
                res = _ps_send_push_to_subscription(
                    subscription_dict=sub,
                    title=title,
                    body=body,
                    url=url,
                )
                if isinstance(res, dict) and res.get("ok"):
                    sent_count += 1
                    used_push_service = True
                elif isinstance(res, dict) and res.get("status_code") in (404, 410):
                    stale_ids.append(sub_id)
                    used_push_service = True
                    errors.append(f"push_service({res.get('status_code')}): {res.get('error')}")
            except Exception:
                pass
        if used_push_service and (sent_count > 0 or stale_ids):
            delete_subscription_ids(stale_ids)
            if errors and sent_count == 0:
                raise RuntimeError(" | ".join(errors))
            return errors

    if not webpush:
        raise RuntimeError("pywebpush missing")

    claim_email = (
        os.environ.get("VAPID_CLAIM_EMAIL", "").strip()
        or os.environ.get("VAPID_CLAIMS_EMAIL", "").strip()
        or VAPID_CLAIM_EMAIL
    )
    vapid_claims = {
        "sub": claim_email if claim_email.startswith("mailto:") else f"mailto:{claim_email}"
    }
    pem_path, is_temp = _resolve_vapid_private_key()

    try:
        for sub_id, sub in subs:
            try:
                webpush(
                    subscription_info=sub,
                    data=payload,
                    vapid_private_key=pem_path,
                    vapid_claims=vapid_claims,
                )
                sent_count += 1
            except WebPushException as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                errors.append(f"WebPushException({status}): {exc}")
                if status in (404, 410):
                    stale_ids.append(sub_id)
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
    finally:
        if is_temp:
            try:
                os.remove(pem_path)
            except OSError:
                pass

    delete_subscription_ids(stale_ids)
    if errors and sent_count == 0:
        raise RuntimeError(" | ".join(errors))
    return errors


def _reminder_scheduler_loop():
    while True:
        try:
            current = now_ist()
            now_str = current_hhmm_ist()
            today_str = current.strftime("%Y-%m-%d")
            conn = open_db_connection()
            try:
                rows = conn.execute(
                    "SELECT id, user_id, name, time, notes, status FROM medicines WHERE status != 'taken' AND time = ?",
                    (now_str,),
                ).fetchall()
            finally:
                conn.close()

            for med in rows:
                uid = med["user_id"]
                if not get_user_subscriptions(uid):
                    continue
                med_time = (med["time"] or "").strip()
                key = (today_str, uid, med["id"], med_time)
                if key not in SENT_REMINDERS:
                    SENT_REMINDERS.add(key)
                    timing = (med["notes"] or "After Food").strip()
                    body = f"Time to take {med['name']} ({timing})"
                    send_push_to_user(
                        uid,
                        title="Medicine Reminder",
                        body=body,
                        url="/dashboard",
                        medicine_id=med["id"],
                    )
        except Exception as exc:
            print("Scheduler error:", exc)
        time.sleep(20)


def start_reminder_scheduler():
    global _SCHEDULER_STARTED
    with _SCHEDULER_LOCK:
        if _SCHEDULER_STARTED:
            return
        threading.Thread(target=_reminder_scheduler_loop, daemon=True).start()
        _SCHEDULER_STARTED = True


start_reminder_scheduler()


@app.route("/test-push", methods=["GET", "POST"])
@app.route("/api/test-push", methods=["GET", "POST"])
@login_required
def test_push():
    uid = g.user["id"]
    subs = get_user_subscriptions(uid)
    if not subs:
        return jsonify({"error": "No subscriptions found."}), 400
    row = get_db().execute(
        "SELECT id, name, notes FROM medicines WHERE user_id = ? AND status != 'taken' ORDER BY id DESC LIMIT 1",
        (uid,),
    ).fetchone()
    med_id = row["id"] if row else None
    timing = (row["notes"] or "After Food").strip() if row else "After Food"
    med_name = row["name"] if row else "medicine"
    try:
        errors = send_push_to_user(
            uid,
            title="Medicine Reminder",
            body=f"Time to take {med_name} ({timing})",
            url="/dashboard",
            medicine_id=med_id,
        )
        return jsonify(
            {
                "status": "sent",
                "subscribers": len(get_user_subscriptions(uid)),
                "medicine_id": med_id,
                "errors": errors,
            }
        )
    except Exception as exc:
        return jsonify({"error": f"{type(exc).__name__}: {exc}"}), 500


if __name__ == "__main__":
    start_reminder_scheduler()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
