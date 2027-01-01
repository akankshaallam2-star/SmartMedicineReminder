import base64
from datetime import date
import json
import os
import tempfile
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from flask import Flask, flash, jsonify, redirect, render_template, request, send_from_directory

try:
    from pywebpush import WebPushException, webpush
except ImportError:
    WebPushException = Exception
    webpush = None

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret")

VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
VAPID_PRIVATE_KEY_FILE = os.environ.get("VAPID_PRIVATE_KEY_FILE", "").strip()
VAPID_CLAIM_EMAIL = os.environ.get("VAPID_CLAIM_EMAIL", "mailto:admin@example.com").strip()

# గమనిక: ప్రొడక్షన్‌లో వీటిని DB / SQLite / Postgres టేబుల్‌లో సేవ్ చేయండి
SUBSCRIPTIONS = []
MEDICINES = []


@app.route("/")
def index():
    return redirect("/dashboard")


@app.route("/dashboard")
def dashboard():
    return render_template(
        "dashboard.html",
        today=date.today().isoformat(),
        medicines=MEDICINES,
    )


def _handle_add_medicine():
    if request.method == "POST":
        name = (request.form.get("name") or request.form.get("medicine_name") or "").strip()
        time_str = (request.form.get("time") or request.form.get("reminder_time") or "").strip()
        notes = (request.form.get("notes") or request.form.get("dosage") or "").strip()
        send_now = request.form.get("send_now") in ("1", "true", "on", "yes")

        if not name:
            flash("మెడిసిన్ పేరు ఇవ్వండి.")
            return redirect("/add-medicine")

        item = {
            "id": len(MEDICINES) + 1,
            "name": name,
            "time": time_str,
            "notes": notes,
            "created_on": date.today().isoformat(),
        }
        MEDICINES.append(item)

        if send_now and SUBSCRIPTIONS:
            try:
                body = f"{name} వేసుకునే సమయం అయింది!" + (f" ({time_str})" if time_str else "")
                send_push_to_all(title="Medicine Reminder", body=body, url="/dashboard")
            except Exception as exc:
                flash(f"మెడిసిన్ సేవ్ అయింది, కానీ పుష్ పంపడంలో లోపం: {exc}")
                return redirect("/dashboard")

        flash("మెడిసిన్ రిమైండర్ సేవ్ అయింది!")
        return redirect("/dashboard")

    # templates/add_medicine.html లేకపోతే చిన్న fallback HTML ఫామ్ చూపిస్తుంది
    template_path = os.path.join(app.root_path, "templates", "add_medicine.html")
    if os.path.exists(template_path):
        return render_template("add_medicine.html", today=date.today().isoformat())

    return """
    <!doctype html>
    <html lang="te">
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
          <input type="text" name="name" required placeholder="ఉదా: Dolo 650">
        </label>
        <label>Reminder Time
          <input type="time" name="time">
        </label>
        <label>Notes / Dosage
          <input type="text" name="notes" placeholder="ఉదా: భోజనం తర్వాత 1 టాబ్లెట్">
        </label>
        <label>
          <input type="checkbox" name="send_now" value="1"> ఇప్పుడే టెస్ట్ నోటిఫికేషన్ పంపండి
        </label>
        <button type="submit">Save Medicine</button>
      </form>
      <p><a href="/dashboard">← Back to Dashboard</a></p>
    </body>
    </html>
    """


@app.route("/add-medicine", methods=["GET", "POST"])
def add_medicine():
    return _handle_add_medicine()


@app.route("/add_medicine", methods=["GET", "POST"])
@app.route("/add", methods=["GET", "POST"])
def add_medicine_legacy():
    return _handle_add_medicine()


@app.route("/service-worker.js")
def service_worker():
    response = send_from_directory("static", "service-worker.js", mimetype="application/javascript")
    response.headers["Service-Worker-Allowed"] = "/"
    return response


@app.route("/manifest.json")
def manifest():
    return send_from_directory("static", "manifest.json", mimetype="application/manifest+json")


@app.route("/vapid-public-key")
def vapid_public_key():
    if not VAPID_PUBLIC_KEY:
        return jsonify({"error": "VAPID_PUBLIC_KEY missing"}), 500
    return jsonify({"publicKey": VAPID_PUBLIC_KEY})


@app.route("/subscribe", methods=["POST"])
def subscribe():
    data = request.get_json(silent=True) or {}
    endpoint = data.get("endpoint")
    if not endpoint:
        return jsonify({"error": "Invalid subscription"}), 400

    existing = [s for s in SUBSCRIPTIONS if s.get("endpoint") != endpoint]
    existing.append(data)
    SUBSCRIPTIONS[:] = existing
    return jsonify({"status": "subscribed"}), 201


def _resolve_vapid_private_key():
    # 1) Render Secret File ఉంటే అదే వాడండి (డిలీట్ చేయకూడదు)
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

    # 2) Fallback: Environment లోని VAPID_PRIVATE_KEY
    raw_key = os.environ.get("VAPID_PRIVATE_KEY", "").strip() or VAPID_PRIVATE_KEY
    cleaned = (raw_key or "").strip().strip('"').strip("'")
    if not cleaned:
        raise ValueError("VAPID_PRIVATE_KEY_FILE or VAPID_PRIVATE_KEY is missing")

    text = cleaned.replace("\\r", "").replace("\\n", "\n").replace("\r", "").strip()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    if lines and lines[0].startswith("-----BEGIN") and lines[-1].startswith("-----END"):
        header, footer = lines[0], lines[-1]
        body = "".join(lines[1:-1]).replace(" ", "")
        wrapped = "\n".join(body[i:i + 64] for i in range(0, len(body), 64))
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
                    from cryptography.hazmat.primitives.asymmetric import ec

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


def send_push_to_all(title, body, url="/dashboard"):
    if not webpush:
        raise RuntimeError("pywebpush missing")

    payload = json.dumps({"title": title, "body": body, "url": url})
    vapid_claims = {
        "sub": VAPID_CLAIM_EMAIL if VAPID_CLAIM_EMAIL.startswith("mailto:") else f"mailto:{VAPID_CLAIM_EMAIL}"
    }
    pem_path, is_temp = _resolve_vapid_private_key()

    remaining = []
    errors = []
    try:
        for sub in SUBSCRIPTIONS:
            try:
                webpush(
                    subscription_info=sub,
                    data=payload,
                    vapid_private_key=pem_path,
                    vapid_claims=vapid_claims,
                )
                remaining.append(sub)
            except WebPushException as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                errors.append(f"WebPushException({status}): {exc}")
                if status not in (404, 410):
                    remaining.append(sub)
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
                remaining.append(sub)
    finally:
        if is_temp:
            try:
                os.remove(pem_path)
            except OSError:
                pass

    SUBSCRIPTIONS[:] = remaining
    if errors and not remaining:
        raise RuntimeError(" | ".join(errors))
    return errors


# టెస్ట్ పూర్తయ్యాక భద్రత కోసం ఈ రూట్‌ను తొలగించండి
@app.route("/test-push", methods=["GET", "POST"])
def test_push():
    if not SUBSCRIPTIONS:
        return jsonify({"error": "No subscriptions found. Click Enable Notifications first."}), 400
    try:
        errors = send_push_to_all(
            title="Medicine Reminder",
            body="మీ మెడిసిన్ వేసుకునే సమయం అయింది!",
            url="/dashboard",
        )
        return jsonify({"status": "sent", "subscribers": len(SUBSCRIPTIONS), "errors": errors})
    except Exception as exc:
        return jsonify({"error": f"{type(exc).__name__}: {exc}"}), 500


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))

