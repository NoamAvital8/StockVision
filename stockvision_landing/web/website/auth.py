import re

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_user, logout_user
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from . import db, limiter
from .models import User


auth = Blueprint("auth", __name__)
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
USERNAME_PATTERN = re.compile(r"^[^\W_][\w.-]{2,29}$", re.UNICODE)


@auth.route("/login", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
def login():
    status_code = 200
    if current_user.is_authenticated:
        return redirect(url_for("views.home"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not email:
            status_code = 400
            flash("יש להזין כתובת אימייל.", "error")
        elif not password:
            status_code = 400
            flash("יש להזין סיסמה.", "error")
        else:
            user = User.query.filter_by(email=email).first()
            if user and user.check_password(password):
                login_user(user)
                flash("התחברת בהצלחה.", "success")
                return redirect(url_for("views.home"))

            status_code = 401
            flash("האימייל או הסיסמה שגויים.", "error")

    return render_template("login.html", active_page="login"), status_code


@auth.route("/register", methods=["GET", "POST"])
@limiter.limit("3 per hour", methods=["POST"])
def register():
    status_code = 200
    if current_user.is_authenticated:
        return redirect(url_for("views.home"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not username:
            status_code = 400
            flash("יש להזין שם משתמש.", "error")
        elif not USERNAME_PATTERN.fullmatch(username):
            status_code = 400
            flash(
                "שם המשתמש חייב להכיל 3-30 אותיות, מספרים, נקודות, מקפים או קווים תחתונים.",
                "error",
            )
        elif not email:
            status_code = 400
            flash("יש להזין כתובת אימייל.", "error")
        elif not EMAIL_PATTERN.fullmatch(email):
            status_code = 400
            flash("יש להזין כתובת אימייל תקינה.", "error")
        elif not password:
            status_code = 400
            flash("יש להזין סיסמה.", "error")
        elif not confirm_password:
            status_code = 400
            flash("יש לאשר את הסיסמה.", "error")
        elif len(password) < 6:
            status_code = 400
            flash("הסיסמה חייבת להכיל לפחות 6 תווים.", "error")
        elif password != confirm_password:
            status_code = 400
            flash("הסיסמה ואישור הסיסמה אינם תואמים.", "error")
        elif User.query.filter(
            func.lower(User.username) == username.casefold()
        ).first():
            status_code = 409
            flash("שם המשתמש כבר קיים במערכת.", "error")
        elif User.query.filter_by(email=email).first():
            status_code = 409
            flash("כתובת האימייל כבר קיימת במערכת.", "error")
        else:
            user = User(username=username, email=email)
            user.set_password(password)
            db.session.add(user)
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                status_code = 409
                flash("שם המשתמש או כתובת האימייל כבר קיימים במערכת.", "error")
            else:
                login_user(user)
                flash("ההרשמה הושלמה בהצלחה.", "success")
                return redirect(url_for("views.home"))

    return render_template("register.html", active_page="register"), status_code


@auth.route("/logout", methods=["POST"])
@limiter.limit("10 per minute")
def logout():
    logout_user()
    flash("התנתקת בהצלחה.", "success")
    return redirect(url_for("views.home"))
