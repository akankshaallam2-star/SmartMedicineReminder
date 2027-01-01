import base64
from datetime import date
from functools import wraps
import json
import os
import sqlite3
import tempfile
from cryptography.hazmat.primitives import serialization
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

# Note: In production, store these in a persistent database (e.g., Postgres or Render Disk).
SUBSCRIPTIONS_BY_USER = {}
MEDICINES_BY_USER = {}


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
            flash("Please log in to continue.")
            return redirect(url_for("login", next=request.path))
        return view_func(*args, **kwargs)

    return wrapped


AUTH_FORM_STYLE = """
<style>
  body { font-family: system-ui, Arial, sans-serif; max-width: 420px; margin: 48px auto; padding: 0 16px; }
  label { display: block; margin-top: 12px; font-weight: 600; }
  input { width: 100%; padding: 10px; margin-top: 4px; box-sizing: border-box; }
  button { margin-top: 16px; width: 100%; padding: 11px; cursor: pointer; }
  .flash { background: #fef3c7; color: #92400e; padding: 10px; border-radius: 8px; margin-bottom: 12px; }
</style>
"""


@app.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect("/dashboard")

    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""

        if not email or len(password) < 6:
            flash("Enter a valid username/email and a password (at least 6 characters).")
            return redirect(url_for("register"))

        db = get_db()
        existing = db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if existing:
            flash("Account already exists. Please log in.")
            return redirect(url_for("login"))

        pw_hash = generate_password_hash(password)
        cur = db.execute(
            "INSERT INTO users (email, password_hash) VALUES (?, ?)",
            (email, pw_hash),
        )
        db.commit()

        session.clear()
        session["user_id"] = cur.lastrowid
        flash("Account created and logged in!")
        return redirect("/dashboard")

    template_path = os.path.join(app.root_path, "templates", "register.html")
    if os.path.exists(template_path):
        return render_template("register.html")

    return f"""
    <!doctype html>
    <html lang="en">
    <head><meta charset="utf-8"><title>Register</title>{AUTH_FORM_STYLE}</head>
    <body>
      <h2>Create Account</h2>
      <form method="post">
        <label>Username or Email <input type="text" name="email" required></label>
        <label>Password <input type="password" name="password" minlength="6" required></label>
        <button type="submit">Register</button>
      </form>
      <p>Already have an account? <a href="/login">Log in</a></p>
    </body>
    </html>
    """


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect("/dashboard")

    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""

        user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if not user or not check_password_hash(user["password_hash"], password):
            flash("Invalid username/email or password.")
            return redirect(url_for("login"))

        session.clear()
        session["user_id"] = user["id"]
        next_url = request.args.get("next") or "/dashboard"
        if not next_url.startswith("/"):
            next_url = "/dashboard"
        return redirect(next_url)

    template_path = os.path.join(app.root_path, "templates", "login.html")
    if os.path.exists(template_path):
        return render_template("login.html")

    return f"""
    <!doctype html>
    <html lang="en">
    <head><meta charset="utf-8"><title>Login</title>{AUTH_FORM_STYLE}</head>
    <body>
      <h2>Login</h2>
      <form method="post">
        <label>Username or Email <input type="text" name="email" required></label>
        <label>Password <input type="password" name="password" required></label>
        <button type="submit">Login</button>
      </form>
      <p>New user? <a href="/register">Create an account</a></p>
    </body>
    </html>
    """


@app.route("/logout")
def logout():
    session.clear()
    flash("Logged out.")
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
        notes = (request.form.get("notes") or request.form.get("dosage") or "").strip()
        send_now = request.form.get("send_now") in ("1", "true", "on", "yes")

        if not name:
            flash("Please enter a medicine name.")
            return redirect("/add-medicine")

        item = {
            "id": len(medicines) + 1,
            "name": name,
            "time": time_str,
            "notes": notes,
            "status": "pending",
            "created_on": date.today().isoformat(),
        }
        medicines.append(item)

        subs = SUBSCRIPTIONS_BY_USER.get(uid, [])
        if send_now and subs:
            try:
                body = f"Time to take {name}!" + (f" ({time_str})" if time_str else "")
                send_push_to_user(
                    uid,
                    title="Medicine Reminder",
                    body=body,
                    url="/dashboard",
                    medicine_id=item["id"],
                )
            except Exception as exc:
                flash(f"Medicine saved, but failed to send push notification: {exc}")
                return redirect("/dashboard")

        flash("Medicine reminder saved!")
        return redirect("/dashboard")

    # Fallback HTML form if templates/add_medicine.html is not present.
    template_path = os.path.join(app.root_path, "templates", "add_medicine.html")
    if os.path.exists(template_path):
        return render_template("add_medicine.html", today=date.today().isoformat(), user=g.user)

    return """
    <!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <title>Add Medicine</title>
      <style>
        body { font-family: sans-serif; max-width: 480px; margin: 40px auto; padding: 0 16px; }
        label { display: block; margin-top: 12px; font-weight: 600; }
        input[type=text], input[type=time] { width: 100%; padding: 8px; margin-top: 4px; }
        button { margin-top: 16px; padding: 10px 16px; cursor: pointer; }
      </style>
    </head>
    <body>
      <h2>Add Medicine</h2>
      <form method="post">
        <label>Medicine Name
          <input type="text" name="name" required placeholder="e.g. Dolo 650">
        </label>
        <label>Reminder Time
          <input type="time" name="time">
        </label>
        <label>Notes / Dosage
          <input type="text" name="notes" placeholder="e.g. 1 tablet after lunch">
        </label>
        <label>
          <input type="checkbox" name="send_now" value="1">
