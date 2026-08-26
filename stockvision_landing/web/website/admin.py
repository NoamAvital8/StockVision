from collections.abc import Callable
from functools import wraps

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload

from . import db, ip_rate_limit_key, limiter
from .models import AdminUser, BugReport, ManagedSymbol, SymbolRequest, User
from .services import report_service, symbol_service


admin = Blueprint("admin", __name__, url_prefix="/admin")


def admin_required(view: Callable[..., object]) -> Callable[..., object]:
    """Require a verified user-ID administrator grant for one view.

    Args:
        view: Flask view function protected by administrator authorization.

    Returns:
        Wrapped view that redirects anonymous users and rejects non-admins.
    """
    @login_required
    @wraps(view)
    def wrapped(*args: object, **kwargs: object) -> object:
        """Reject non-administrators before invoking the protected view."""
        if not current_user.is_admin:
            abort(403)
        return view(*args, **kwargs)

    return wrapped


@admin.route("/")
@admin_required
def index() -> str:
    """Render symbols, administrators, and every currently open user report.

    :return: The rendered administrator page with open bug-report records.
    """
    active_symbols = (
        ManagedSymbol.query.filter_by(is_active=True)
        .order_by(ManagedSymbol.symbol.asc())
        .all()
    )

    request_rows = (
        SymbolRequest.query.join(User)
        .filter(SymbolRequest.status == "pending")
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
    admin_rows = [
        {
            "record": record,
            "user": record.user,
            "is_current": record.user_id == current_user.id,
        }
        for record in admin_records
    ]
    open_bug_reports = (
        BugReport.query.options(joinedload(BugReport.user))
        .filter(BugReport.fixed.is_(None))
        .order_by(BugReport.created_at.asc(), BugReport.id.asc())
        .all()
    )

    return render_template(
        "admin.html",
        active_page="admin",
        active_symbols=active_symbols,
        grouped_requests=grouped_requests,
        total_request_count=len(request_rows),
        admin_rows=admin_rows,
        open_bug_reports=open_bug_reports,
    )


@admin.route("/bug-reports/<int:report_id>/fixed", methods=["POST"])
@admin_required
@limiter.limit("30 per minute")
@limiter.limit("100 per minute", key_func=ip_rate_limit_key)
def mark_bug_report_fixed(report_id: int) -> Response:
    """Close one report with an optional note and notify its reporting user.

    :param report_id: Internal identifier of the open report selected by the
        administrator.
    :return: A redirect after an atomic close, or a defined validation error.
    """
    if "resolution_note" in request.files:
        abort(400, description="The resolution note must be plain text.")
    raw_resolution_note = request.form.get("resolution_note", "")
    try:
        _, notification_event = report_service.mark_bug_report_fixed(
            report_id,
            raw_resolution_note,
        )
    except report_service.ReportValidationError as exc:
        abort(exc.status_code, description=str(exc))
    except report_service.ReportNotFoundError as exc:
        abort(404, description=str(exc))
    except report_service.ReportAlreadyFixedError as exc:
        abort(409, description=str(exc))
    except report_service.ReportPersistenceError as exc:
        abort(503, description=str(exc))
    if notification_event is None:
        flash("הפנייה של המשתמש שנמחק סומנה כטופלה.", "success")
    else:
        flash("הפנייה סומנה כטופלה ונשלחה הודעה למשתמש.", "success")
    return redirect(url_for("admin.index"))


@admin.route("/symbols/add", methods=["POST"])
@admin_required
@limiter.limit("5 per minute")
@limiter.limit("25 per minute", key_func=ip_rate_limit_key)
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
@limiter.limit("75 per minute", key_func=ip_rate_limit_key)
def remove_symbol(symbol: str) -> Response:
    """Deactivate one currently supported stock symbol.

    Args:
        symbol: Stock ticker supplied by the administrator route.

    Returns:
        Redirect to the administrator page after successful deactivation.
    """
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


@admin.post("/symbol-requests/<symbol>/reject")
@admin_required
@limiter.limit("20 per minute")
@limiter.limit("75 per minute", key_func=ip_rate_limit_key)
def reject_symbol_requests(symbol: str) -> Response:
    """Reject all pending requests for one symbol with a visible reason.

    :param symbol: Stock symbol shared by the grouped requests.
    :return: Redirect to the administrator page after a defined outcome.
    """
    if "resolution_note" in request.files:
        abort(400, description="The rejection reason must be plain text.")
    try:
        updated = symbol_service.reject_pending_symbol_requests(
            symbol,
            request.form.get("resolution_note", ""),
        )
    except symbol_service.SymbolPairValidationError as exc:
        abort(400, description=str(exc))
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Could not reject symbol requests.")
        abort(503, description="The symbol requests could not be updated.")
    if updated == 0:
        abort(404, description="No pending requests exist for this symbol.")
    flash(f"{updated} בקשות עבור {symbol_service.normalize_symbol(symbol)} נדחו.", "success")
    return redirect(url_for("admin.index"))


@admin.route("/users/add", methods=["POST"])
@admin_required
@limiter.limit("10 per minute")
@limiter.limit("40 per minute", key_func=ip_rate_limit_key)
def add_admin() -> Response:
    """Grant administrator access to one existing verified user.

    Args:
        None. The normalized account email is read from the submitted form.

    Returns:
        Redirect to the administrator page after the grant is persisted.
    """
    email = request.form.get("email", "").strip().lower()
    if not email or "@" not in email:
        abort(400, description="A valid email address is required.")
    user = User.query.filter_by(email=email).first()
    if user is None:
        abort(404, description="No registered user has this email address.")
    if user.email_verified_at is None:
        abort(409, description="The user's email address is not verified.")

    if AdminUser.query.filter_by(user_id=user.id).first() is not None:
        abort(409, description=f"{email} is already an administrator.")

    db.session.add(
        AdminUser(
            user_id=user.id,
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
@limiter.limit("40 per minute", key_func=ip_rate_limit_key)
def remove_admin(admin_id: int) -> Response:
    """Remove one administrator grant without permitting self-removal.

    Args:
        admin_id: Database identifier of the administrator grant.

    Returns:
        Redirect to the administrator page after successful removal.
    """
    admin_record = db.session.get(AdminUser, admin_id)
    if admin_record is None:
        abort(404, description="The administrator was not found.")
    if admin_record.user_id == current_user.id:
        abort(403, description="An administrator cannot remove their own access.")

    email = admin_record.email
    db.session.delete(admin_record)
    db.session.commit()
    flash(f"הרשאת המנהל של {email} הוסרה.", "success")
    return redirect(url_for("admin.index"))
