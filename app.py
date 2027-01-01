from datetime import datetime
from flask import Flask, render_template, redirect, url_for, request, jsonify

app = Flask(__name__)
medicines = []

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
        time = request.form.get("time", "").strip()
        meal_timing = request.form.get("meal_timing", "After Food").strip()
        if name and time:
            medicines.append({
                "name": name,
                "time": time,
                "meal_timing": meal_timing,
                "taken_date": ""
            })
        return redirect(url_for("dashboard"))
    return render_template("dashboard.html", medicines=medicines, today=datetime.now().strftime("%Y-%m-%d"))

@app.route("/taken", methods=["POST"])
def mark_taken():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip().lower()
    time = (data.get("time") or "").strip()
    today = datetime.now().strftime("%Y-%m-%d")

    for med in medicines:
        if med.get("name", "").strip().lower() == name and med.get("time", "").strip() == time:
            med["taken_date"] = today
    return jsonify({"ok": True, "taken_date": today})

@app.route("/delete/<int:index>")
def delete_medicine(index):
    if 0 <= index < len(medicines):
        medicines.pop(index)
    return redirect(url_for("dashboard"))

if __name__ == "__main__":
    app.run(debug=True)

