@app.route("/delete/<int:index>")
def delete_medicine(index):
    if 0 <= index < len(medicines):
        medicines.pop(index)
    return redirect(url_for("dashboard"))
