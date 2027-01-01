from flask import Flask, render_template, redirect, url_for, request

app = Flask(__name__)
medicines = []

@app.route("/", methods=["GET", "POST"])
def home():
    if request.method == "POST":
        return redirect(url_for("dashboard"))
    return render_template("login.html")

@app.route("/dashboard")
def dashboard():
    return render_template("dashboard.html", medicines=medicines)

@app.route("/add", methods=["GET", "POST"])
def add_medicine():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        time = request.form.get("time", "").strip()
        meal_timing = request.form.get("meal_timing", "After Food").strip()
        if name:
            medicines.append({
                "name": name,
                "time": time,
                "meal_timing": meal_timing
            })
        return redirect(url_for("dashboard"))
    return render_template("dashboard.html", medicines=medicines)

@app.route("/delete/<int:index>")
def delete_medicine(index):
    if 0 <= index < len(medicines):
        medicines.pop(index)
    return redirect(url_for("dashboard"))

if __name__ == "__main__":
    app.run(debug=True)
