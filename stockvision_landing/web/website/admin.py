from functools import wraps

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from . import db, limiter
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
def index() -> str:
    """Render active symbols, validated requests, and administrator records.

    Args:
        None.

    Returns:
        The rendered administrator page.
    """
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
        if (
            not grouped_requests
            or grouped_requests[-1]["symbol"] != row.symbol
            or grouped_requests[-1]["company_name"] != row.company_name
        ):
            grouped_requests.append(
                {
                    "symbol": row.symbol,
                    "company_name": row.company_name,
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
@limiter.limit("5 per minute")
def add_symbol() -> Response:
    """Validate and activate one exact official symbol/company pair.

    Args:
        None. Symbol and company name are read from the submitted form.

    Returns:
        A redirect to the administrator page after successful activation.
    """
    try:
        catalog_record = symbol_service.validate_symbol_company_pair(
            request.form.get("symbol", ""),
            request.form.get("company_name", ""),
        )
    except symbol_service.SymbolPairValidationError as exc:
        status_code = 422 if exc.code in {"unknown_symbol", "symbol_name_mismatch"} else 400
        abort(status_code, description=str(exc))

    symbol = catalog_record.symbol

    existing = db.session.get(ManagedSymbol, symbol)
    if existing is not None and existing.is_active:
        abort(409, description=f"{symbol} is already active.")

    try:
        has_history = symbol_service.verify_symbol_has_history(symbol)
    except symbol_service.SymbolVerificationUnavailable:
        abort(503, description="The market-data provider is unavailable.")
    if not has_history:
        abort(422, description=f"{symbol} has no recent Yahoo price history.")

    symbol_service.mark_catalog_symbol_verified(catalog_record)
    symbol_service.activate_symbol(
        symbol,
        catalog_record.security_name,
        current_user.id,
    )
    flash(
        f"{symbol} נוסף בהצלחה. שירות התחזיות יכלול אותו בהפעלה הבאה של האתר.",
        "success",
    )
    return redirect(url_for("admin.index"))


@admin.route("/symbols/<symbol>/remove", methods=["POST"])
@admin_required
@limiter.limit("20 per minute")
def remove_symbol(symbol):
    symbol = symbol_service.normalize_symbol(symbol)
    if not symbol_service.is_valid_symbol(symbol):
        abort(400, description="The stock symbol is invalid.")

    if symbol_service.deactivate_symbol(symbol):
        flash(
            f"{symbol} הוסר. שירות התחזיות יפסיק לכלול אותו בהפעלה הבאה.",
            "success",
        )
    else:
        abort(404, description=f"{symbol} is not active.")
    return redirect(url_for("admin.index"))


@admin.route("/users/add", methods=["POST"])
@admin_required
@limiter.limit("10 per minute")
def add_admin():
    email = request.form.get("email", "").strip().lower()
    if not email or "@" not in email:
        abort(400, description="A valid email address is required.")
    user = User.query.filter_by(email=email).first()
    if user is None:
        abort(404, description="No registered user has this email address.")

    if AdminUser.query.filter_by(email=email).first() is not None:
        abort(409, description=f"{email} is already an administrator.")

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
@limiter.limit("10 per minute")
def remove_admin(admin_id):
    admin_record = db.session.get(AdminUser, admin_id)
    if admin_record is None:
        abort(404, description="The administrator was not found.")
    if admin_record.email == PRIMARY_ADMIN_EMAIL:
        abort(403, description="The primary administrator cannot be removed.")
    if admin_record.email == current_user.email.lower():
        abort(403, description="An administrator cannot remove their own access.")

    email = admin_record.email
    db.session.delete(admin_record)
    db.session.commit()
    flash(f"הרשאת המנהל של {email} הוסרה.", "success")
    return redirect(url_for("admin.index"))
