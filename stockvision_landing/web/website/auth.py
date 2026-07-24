from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_user, logout_user

from . import db
from .models import User


auth = Blueprint("auth", __name__)


@auth.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("views.home"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not email:
            flash("יש להזין כתובת אימייל.", "error")
        elif not password:
            flash("יש להזין סיסמה.", "error")
        else:
            user = User.query.filter_by(email=email).first()
            if user and user.check_password(password):
                login_user(user)
                flash("התחברת בהצלחה.", "success")
                return redirect(url_for("views.home"))

            flash("האימייל או הסיסמה שגויים.", "error")

    return render_template("login.html", active_page="login")


@auth.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("views.home"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not username:
            flash("יש להזין שם משתמש.", "error")
        elif not email:
            flash("יש להזין כתובת אימייל.", "error")
        elif not password:
            flash("יש להזין סיסמה.", "error")
        elif not confirm_password:
            flash("יש לאשר את הסיסמה.", "error")
        elif len(password) < 6:
            flash("הסיסמה חייבת להכיל לפחות 6 תווים.", "error")
        elif password != confirm_password:
            flash("הסיסמה ואישור הסיסמה אינם תואמים.", "error")
        elif User.query.filter_by(email=email).first():
            flash("כתובת האימייל כבר קיימת במערכת.", "error")
        else:
            user = User(username=username, email=email)
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
            login_user(user)
            flash("ההרשמה הושלמה בהצלחה.", "success")
            return redirect(url_for("views.home"))

    return render_template("register.html", active_page="register")


@auth.route("/logout")
def logout():
    logout_user()
    flash("התנתקת בהצלחה.", "success")
    return redirect(url_for("views.home"))
