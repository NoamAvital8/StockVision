import json

from flask import Blueprint, Response, render_template
from flask_login import current_user, login_required


views = Blueprint("views", __name__)


@views.route("/")
def home():
    return render_template("home.html", active_page="home")


@views.route("/dashboard")
@login_required
def dashboard():
    return render_template("dashboard.html", active_page="dashboard", username=current_user.username)


@views.route("/status")
def status():
    payload = {"version": "1.0", "status": "OK"}
    return Response(
        json.dumps(payload, ensure_ascii=False),
        mimetype="application/json",
    )
