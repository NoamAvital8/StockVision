from functools import wraps

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from . import db
from .models import AdminUser, ManagedSymbol, PRIMARY_ADMIN_EMAIL, SymbolRequest, User
from .services import symbol_service


admin = Blueprint("admin", __name__, url_prefix="/admin")


def admin_required(view):
    @login_required
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user.is_admin:
            abort(403)
        return view(*args, **kwargs)

    return wrapped


@admin.route("/")
@admin_required
def index():
    active_symbols = (
        ManagedSymbol.query.filter_by(is_active=True)
        .order_by(ManagedSymbol.symbol.asc())
        .all()
    )

    request_rows = (
        SymbolRequest.query.join(User)
        .order_by(SymbolRequest.symbol.asc(), SymbolRequest.created_at.asc())
        .all()
    )
    grouped_requests = []
    for row in request_rows:
        if not grouped_requests or grouped_requests[-1]["symbol"] != row.symbol:
            grouped_requests.append(
                {
                    "symbol": row.symbol,
                    "requesters": [],
                }
            )
        grouped_requests[-1]["requesters"].append(row.user)

    admin_records = AdminUser.query.order_by(AdminUser.created_at.asc()).all()
    registered_users = {
        user.email: user
        for user in User.query.filter(
            User.email.in_([record.email for record in admin_records])
        ).all()
    }
    admin_rows = [
        {
            "record": record,
            "user": registered_users.get(record.email),
            "is_primary": record.email == PRIMARY_ADMIN_EMAIL,
            "is_current": record.email == current_user.email.lower(),
        }
        for record in admin_records
    ]

    return render_template(
        "admin.html",
        active_page="admin",
        active_symbols=active_symbols,
        grouped_requests=grouped_requests,
        total_request_count=len(request_rows),
        admin_rows=admin_rows,
    )


@admin.route("/symbols/add", methods=["POST"])
@admin_required
def add_symbol():
    symbol = symbol_service.normalize_symbol(request.form.get("symbol", ""))
    if not symbol_service.is_valid_symbol(symbol):
        flash("יש להזין סימול תקין באורך של עד 16 תווים.", "error")
        return redirect(url_for("admin.index"))

    existing = db.session.get(ManagedSymbol, symbol)
    if existing is not None and existing.is_active:
        flash(f"{symbol} כבר נמצא ברשימת הסימולים.", "success")
        return redirect(url_for("admin.index"))

    symbol_service.activate_symbol(symbol, current_user.id)
    flash(
        f"{symbol} נוסף בהצלחה. שירות התחזיות יכלול אותו בהפעלה הבאה של האתר.",
        "success",
    )
    return redirect(url_for("admin.index"))


@admin.route("/symbols/<symbol>/remove", methods=["POST"])
@admin_required
def remove_symbol(symbol):
    symbol = symbol_service.normalize_symbol(symbol)
    if not symbol_service.is_valid_symbol(symbol):
        flash("הסימול שביקשת להסיר אינו תקין.", "error")
        return redirect(url_for("admin.index"))

    if symbol_service.deactivate_symbol(symbol):
        flash(
            f"{symbol} הוסר. שירות התחזיות יפסיק לכלול אותו בהפעלה הבאה.",
            "success",
        )
    else:
        flash(f"{symbol} אינו נמצא ברשימת הסימולים הפעילים.", "error")
    return redirect(url_for("admin.index"))


@admin.route("/users/add", methods=["POST"])
@admin_required
def add_admin():
    email = request.form.get("email", "").strip().lower()
    user = User.query.filter_by(email=email).first()
    if user is None:
        flash("לא נמצא משתמש רשום עם כתובת האימייל הזו.", "error")
        return redirect(url_for("admin.index"))

    if AdminUser.query.filter_by(email=email).first() is not None:
        flash(f"{email} כבר מוגדר כמשתמש מנהל.", "success")
        return redirect(url_for("admin.index"))

    db.session.add(
        AdminUser(
            email=email,
            added_by_user_id=current_user.id,
        )
    )
    db.session.commit()
    flash(f"{user.username} נוסף כמשתמש מנהל.", "success")
    return redirect(url_for("admin.index"))


@admin.route("/users/<int:admin_id>/remove", methods=["POST"])
@admin_required
def remove_admin(admin_id):
    admin_record = db.session.get(AdminUser, admin_id)
    if admin_record is None:
        flash("משתמש המנהל לא נמצא.", "error")
        return redirect(url_for("admin.index"))
    if admin_record.email == PRIMARY_ADMIN_EMAIL:
        flash("לא ניתן להסיר את מנהל המערכת הראשי.", "error")
        return redirect(url_for("admin.index"))
    if admin_record.email == current_user.email.lower():
        flash("לא ניתן להסיר את הרשאת המנהל של החשבון המחובר.", "error")
        return redirect(url_for("admin.index"))

    email = admin_record.email
    db.session.delete(admin_record)
    db.session.commit()
    flash(f"הרשאת המנהל של {email} הוסרה.", "success")
    return redirect(url_for("admin.index"))
