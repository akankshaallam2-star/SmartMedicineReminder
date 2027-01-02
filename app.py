import base64
from datetime import date
from functools import wraps
import json
import os
import sqlite3
import tempfile
import threading
import time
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

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret")

DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(app.root_path, "reminder.db"))

VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
VAPID_PRIVATE_KEY_FILE = os.environ.get("VAPID_PRIVATE_KEY_FILE", "").strip()
VAPID_CLAIM_EMAIL = os.environ.get("VAPID_CLAIM_EMAIL", "mailto:admin@example.com").strip()

SUBSCRIPTIONS_BY_USER = {}
MEDICINES_BY_USER = {}
SENT_REMINDERS = set()
_SCHEDULER_STARTED = False
_SCHEDULER_LOCK = threading.Lock()


def get_db():
    if "db" not in g:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        g.db = conn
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
    conn = sqlite3.connect(DB_PATH)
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
    conn.commit()
    conn.close()


init_db()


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


AUTH_FORM_STYLE = """
<style>
  body { font-family: system-ui, Arial, sans-serif; max-width: 420px; margin: 48px auto; padding: 0 16px; }
  label { display: block; margin-top: 12px; font-weight: 600; }
  input { width: 100%; padding: 10px; margin-top: 4px; box-sizing: border-box; border-radius: 8px; border: 1px solid #cbd5e1; }
  button { margin-top: 16px; width: 100%; padding: 11px; cursor: pointer; border: 0; border-radius: 8px; background: #0f172a; color: #fff; font-weight: 600; }
  .flash { background: #fef3c7; color: #92400e; padding: 10px; border-radius: 8px; margin-bottom: 12px; }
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

    return f"""
    <!doctype html>
    <html lang="en">
    <head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Login</title>{AUTH_FORM_STYLE}</head>
    <body>
      <h2>Login</h2>
      <form method="post">
        <label>Name <input type="text" name="email" required placeholder="Enter your name"></label>
        <label>Password <input type="password" name="password" required placeholder="Enter password"></label>
        <button type="submit">Login</button>
      </form>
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
    return redirect("/dashboard" if g.user else "/login")


@app.route("/dashboard")
@login_required
def dashboard():
    uid = g.user["id"]
    medicines = MEDICINES_BY_USER.setdefault(uid, [])
    return render_template(
        "dashboard.html",
        today=date.today().isoformat(),
        medicines=medicines,
        user=g.user,
    )


def _handle_add_medicine():
    uid = g.user["id"]
    medicines = MEDICINES_BY_USER.setdefault(uid, [])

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

        item = {
            "id": len(medicines) + 1,
            "name": name,
            "time": time_str,
            "notes": food_timing,
            "status": "pending",
            "created_on": date.today().isoformat(),
        }
        medicines.append(item)

        subs = SUBSCRIPTIONS_BY_USER.get(uid, [])
        if send_now and subs:
            try:
                body = f"Time to take {name} ({food_timing})"
                send_push_to_user(
                    uid,
                    title="Medicine Reminder",
                    body=body,
                    url="/dashboard",
                    medicine_id=item["id"],
                )
            except Exception as exc:
                flash(f"Medicine saved, push failed: {exc}")
                return redirect("/dashboard")

        flash("Medicine reminder saved!")
        return redirect("/dashboard")

    return """
    <!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Add Medicine</title>
      <style>
        body { font-family: system-ui, Arial, sans-serif; max-width: 480px; margin: 40px auto; padding: 0 16px; }
        label.field { display: block; margin-top: 14px; font-weight: 600; }
        input[type=text], input[type=time] { width: 100%; padding: 10px; margin-top: 6px; box-sizing: border-box; border-radius: 8px; border: 1px solid #cbd5e1; }
        .food-group { display: flex; gap: 12px; margin-top: 8px; }
        .food-option { flex: 1; display: flex; align-items: center; gap: 8px; padding: 10px; border: 1px solid #cbd5e1; border-radius: 8px; cursor: pointer; font-weight: 500; }
        button { margin-top: 20px; width: 100%; padding: 12px; border: 0; border-radius: 8px; background: #0f172a; color: #fff; font-weight: 600; cursor: pointer; }
        .hidden-hook { display: none !important; }
      </style>
    </head>
    <body>
      <h2>Add Medicine</h2>
      <form method="post">
        <label class="field">Medicine Name
          <input type="text" name="name" required placeholder="e.g. Dolo 650">
        </label>
        <label class="field">Reminder Time
          <input type="time" name="time" required>
        </label>
        <div class="field">Food Timing</div>
        <div class="food-group">
          <label class="food-option">
            <input type="radio" name="food_timing" value="Before Food" required> Before Food
          </label>
          <label class="food-option">
            <input type="radio" name="food_timing" value="After Food" checked required> After Food
          </label>
        </div>

        <label class="hidden-hook" aria-hidden="true">
          <input type="checkbox" name="send_now" value="1" checked> Send test notification now
        </label>

        <button type="submit">Save Medicine</button>
      </form>

      <p class="hidden-hook" aria-hidden="true"><a href="/dashboard">Back to Dashboard</a></p>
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
    medicines = MEDICINES_BY_USER.setdefault(uid, [])
    payload = request.get_json(silent=True) or {}
    status = (payload.get("status") or "").strip().lower()

    if status not in ("pending", "taken", "not_taken"):
        return jsonify({"error": "Invalid status"}), 400

    for med in medicines:
        if med["id"] == med_id:
            med["status"] = status
            return jsonify({"id": med_id, "status": status})

    return jsonify({"error": "Medicine not found"}), 404


@app.route("/api/medicines/<int:med_id>/delete", methods=["POST"])
@login_required
def delete_medicine(med_id):
    uid = g.user["id"]
    medicines = MEDICINES_BY_USER.setdefault(uid, [])
    new_list = [m for m in medicines if m["id"] != med_id]
    if len(new_list) == len(medicines):
        return jsonify({"error": "Medicine not found"}), 404

    MEDICINES_BY_USER[uid] = new_list
    stale_keys = [k for k in SENT_REMINDERS if k[1] == uid and k[2] == med_id]
    for k in stale_keys:
        SENT_REMINDERS.discard(k)

    return jsonify({"deleted": med_id})


@app.route("/api/medicines/pending")
@login_required
def pending_medicines():
    uid = g.user["id"]
    medicines =
