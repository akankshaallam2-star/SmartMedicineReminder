from datetime import datetime
import json
import os
from flask import Flask, render_template, redirect, url_for, request, jsonify
from pywebpush import webpush, WebPushException

app = Flask(__name__)
medicines = []
push_subscriptions = []


@app.route("/", methods=["GET", "POST"])
def home():
    if request.method == "POST":
        return redirect(url_for("dashboard"))
    return render_template("login.html")


@app.route("/dashboard")
def dashboard():
    today = datetime.now().strftime("%Y-%m-%d")
    return render_template("dashboard.html", medicines=medicines, today=today)


@app.route("/add", methods=["GET", "POST"])
def add_medicine():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if name:
            medicines.append({"name": name})
        return redirect(url_for("dashboard"))
    return render_template("add.html")


@app.route("/vapid-public-key")
def vapid_public_key():
    return jsonify({"publicKey": os.environ.get("VAPID_PUBLIC_KEY", "").strip()})


@app.route("/subscribe", methods=["POST"])
def subscribe():
    data = request.get_json(silent=True) or {}
    endpoint = data.get("endpoint")
    if not endpoint:
        return jsonify({"error": "Invalid subscription"}), 400

    existing = [s for s in push_subscriptions if s.get("endpoint") != endpoint]
    existing.append(data)
    push_subscriptions.clear()
    push_subscriptions.extend(existing)
    return jsonify({"status": "subscribed"}), 201


def send_push_to_all(title, body, url="/dashboard"):
    private_key = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
    claim_email = os.environ.get("VAPID_CLAIM_EMAIL", "").strip()
    if not private_key or not claim_email:
        return

    payload = json.dumps({"title": title, "body": body, "url": url})
    for sub in list(push_subscriptions):
        try:
            webpush(
                subscription_info=sub,
                data=payload,
                vapid_private_key=private_key,
                vapid_claims={"sub": claim_email},
            )
        except WebPushException as e:
            status_code = getattr(e.response, "status_code", None)
            if status_code in (404, 410):
                push_subscriptions.remove(sub)


if __name__ == "__main__":
    app.run(debug=True)

