"""Authenticated stock-rule and browser-push HTTP endpoints."""

from __future__ import annotations

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required

from . import ip_rate_limit_key, limiter
from .models import BugReport, ManagedSymbol, StockNotification
from .services import notification_service, report_service, symbol_service


notifications = Blueprint("notifications", __name__)
BUG_REPORTS_PER_PAGE = 25


def _web_push_configuration_ready() -> bool:
    """Return whether this process can both subscribe and deliver Web Push."""

    return all(
        str(current_app.config.get(name, "")).strip()
        for name in (
            "VAPID_PUBLIC_KEY",
            "VAPID_PRIVATE_KEY",
            "VAPID_CLAIMS_SUBJECT",
        )
    )


def _normalized_active_symbol(value: str) -> str:
    if not symbol_service.is_valid_symbol(value):
        abort(400, description="The stock symbol is invalid.")
    symbol = symbol_service.normalize_symbol(value)
    managed = ManagedSymbol.query.filter_by(symbol=symbol, is_active=True).first()
    if managed is None:
        abort(404, description="The stock is not active on this site.")
    return symbol


def _positive_page_number(parameter_name: str) -> int:
    """Read one optional positive integer query-string page parameter.

    :param parameter_name: Query-string field whose value should be parsed.
    :return: The supplied positive page number, or 1 when it is absent.
    """
    raw_value = request.args.get(parameter_name)
    if raw_value is None:
        return 1
    if not isinstance(raw_value, str) or not raw_value.isdigit():
        abort(400, description="The page number must be a positive integer.")
    page_number = int(raw_value)
    if page_number < 1:
        abort(400, description="The page number must be a positive integer.")
    return page_number


def _render_stock_notification_form(
    symbol: str,
    *,
    error: str | None = None,
    status: int = 200,
):
    rules = (
        StockNotification.query.filter_by(
            user_id=current_user.id,
            stock_symbol=symbol,
            triggered_at=None,
        )
        .order_by(StockNotification.condition_type.asc())
        .all()
    )
    return (
        render_template(
            "notification_settings.html",
            active_page="stocks",
            username=current_user.username,
            symbol=symbol,
            rules=rules,
            error=error,
            notification_count=notification_service.active_stock_notification_count(
                current_user.id
            ),
            notification_limit=notification_service.MAX_STOCK_NOTIFICATIONS,
            web_push_available=(
                _web_push_configuration_ready()
                and notification_service.user_has_active_push_subscription(
                    current_user.id
                )
            ),
            vapid_public_key=(
                str(current_app.config.get("VAPID_PUBLIC_KEY", "")).strip()
                if _web_push_configuration_ready()
                else ""
            ),
        ),
        status,
    )


@notifications.route("/notifications", methods=["GET"])
@login_required
@limiter.limit("60 per minute")
def notifications_overview() -> str:
    """List the user's active price rules and persistent support requests.

    Bug reports are paginated because fixed records are deliberately retained
    instead of being deleted. Reports are isolated by authenticated user ID.

    :return: The combined notifications and support-request overview page.
    """
    rules = (
        StockNotification.query.filter_by(
            user_id=current_user.id,
            triggered_at=None,
        )
        .order_by(StockNotification.stock_symbol.asc(), StockNotification.condition_type.asc())
        .all()
    )
    bug_page = _positive_page_number("bug_page")
    bug_report_count = BugReport.query.filter_by(user_id=current_user.id).count()
    bug_page_count = max(
        1,
        (bug_report_count + BUG_REPORTS_PER_PAGE - 1) // BUG_REPORTS_PER_PAGE,
    )
    if bug_page > bug_page_count:
        abort(404, description="The requested bug-report page does not exist.")
    bug_offset = (bug_page - 1) * BUG_REPORTS_PER_PAGE
    reports = (
        BugReport.query.filter_by(user_id=current_user.id)
        .order_by(BugReport.created_at.desc(), BugReport.id.desc())
        .offset(bug_offset)
        .limit(BUG_REPORTS_PER_PAGE)
        .all()
    )
    bug_report_rows = [
        {
            "number": bug_report_count - bug_offset - index,
            "report": report,
        }
        for index, report in enumerate(reports)
    ]
    return render_template(
        "notifications_overview.html",
        active_page="notifications",
        rules=rules,
        notification_count=len(rules),
        notification_limit=notification_service.MAX_STOCK_NOTIFICATIONS,
        bug_report_rows=bug_report_rows,
        bug_report_count=bug_report_count,
        bug_page=bug_page,
        bug_page_count=bug_page_count,
        follows_all_buy_signals=(
            notification_service.user_follows_all_buy_signals(current_user.id)
        ),
        web_push_available=(
            _web_push_configuration_ready()
            and notification_service.user_has_active_push_subscription(
                current_user.id
            )
        ),
        vapid_public_key=(
            str(current_app.config.get("VAPID_PUBLIC_KEY", "")).strip()
            if _web_push_configuration_ready()
            else ""
        ),
    )


@notifications.route("/notifications/buy-signals/follow-all", methods=["POST"])
@login_required
@limiter.limit("10 per minute")
@limiter.limit("50 per minute", key_func=ip_rate_limit_key)
def follow_all_buy_signals() -> Response:
    """Persist the current user's opt-in to future all-stock BUY digests."""

    notification_service.follow_all_buy_signals(current_user.id)
    return redirect(url_for("notifications.notifications_overview"))


@notifications.route("/notifications/buy-signals/unfollow-all", methods=["POST"])
@login_required
@limiter.limit("10 per minute")
@limiter.limit("50 per minute", key_func=ip_rate_limit_key)
def unfollow_all_buy_signals() -> Response:
    """Remove the current user's all-stock BUY-digest preference."""

    notification_service.unfollow_all_buy_signals(current_user.id)
    return redirect(url_for("notifications.notifications_overview"))


@notifications.route("/notifications/bug-reports/<int:report_id>/delete", methods=["POST"])
@login_required
@limiter.limit("20 per minute")
@limiter.limit("100 per minute", key_func=ip_rate_limit_key)
def delete_bug_report(report_id: int) -> Response:
    """Delete one support request owned by the authenticated user.

    Ownership is checked in the same database lookup used for deletion, so a
    user cannot discover or remove another account's report. Because the
    administrator page reads the same ``bug_reports`` table, a successful
    deletion removes the request from both views immediately.

    :param report_id: Database identifier submitted from the user's support
        request table.
    :return: Redirect to the combined notifications and support page.
    """
    try:
        report_service.delete_user_bug_report(current_user.id, report_id)
    except report_service.ReportNotFoundError as exc:
        abort(404, description=str(exc))
    except report_service.ReportPersistenceError as exc:
        abort(503, description=str(exc))
    flash("הפנייה נמחקה.", "success")
    return redirect(url_for("notifications.notifications_overview"))


@notifications.route("/notifications/stocks/<symbol>/new", methods=["GET", "POST"])
@login_required
@limiter.limit("30 per minute")
@limiter.limit(
    "150 per minute",
    methods=["POST"],
    key_func=ip_rate_limit_key,
)
def new_stock_notification(symbol: str):
    """Create a price rule for any active stock, independent of watchlists."""

    symbol = _normalized_active_symbol(symbol)
    if request.method == "GET":
        return _render_stock_notification_form(symbol)

    try:
        notification_service.create_stock_notification(
            current_user.id,
            symbol,
            request.form.get("target_price", ""),
            request.form.get("condition_type", ""),
            request.form.get("delivery_channel", "email"),
        )
    except notification_service.InactiveStockError as exc:
        abort(404, description=str(exc))
    except notification_service.DuplicateStockNotificationError:
        return _render_stock_notification_form(
            symbol,
            error="כבר קיימת התראה פעילה בכיוון הזה עבור המניה.",
            status=409,
        )
    except notification_service.StockNotificationLimitError:
        return _render_stock_notification_form(
            symbol,
            error=f"ניתן להגדיר עד {notification_service.MAX_STOCK_NOTIFICATIONS} התראות פעילות.",
            status=409,
        )
    except notification_service.WebPushUnavailableError:
        return _render_stock_notification_form(
            symbol,
            error="יש להפעיל התראות באפליקציה המותקנת לפני בחירה בהתראת Web Push.",
            status=422,
        )
    except notification_service.NotificationValidationError:
        return _render_stock_notification_form(
            symbol,
            error="פרטי ההתראה אינם תקינים. בדקו את השדות ונסו שוב.",
            status=400,
        )
    flash("ההתראה נשמרה בהצלחה.", "success")
    return redirect(url_for("views.stock_detail", symbol=symbol))


@notifications.route("/notifications/stocks/<int:notification_id>/delete", methods=["POST"])
@login_required
@limiter.limit("30 per minute")
@limiter.limit("150 per minute", key_func=ip_rate_limit_key)
def delete_stock_notification(notification_id: int) -> Response:
    """Delete one active price rule owned by the signed-in user."""

    try:
        notification = StockNotification.query.filter_by(
            id=notification_id,
            user_id=current_user.id,
        ).first()
        if notification is None:
            raise notification_service.NotificationNotFoundError(
                "Stock notification was not found."
            )
        symbol = notification.stock_symbol
        notification_service.delete_stock_notification(
            current_user.id,
            notification_id,
        )
    except notification_service.NotificationNotFoundError as exc:
        abort(404, description=str(exc))
    flash("ההתראה נמחקה.", "success")
    return redirect(url_for("notifications.new_stock_notification", symbol=symbol))


@notifications.route("/api/notifications/push-subscriptions", methods=["POST"])
@login_required
@limiter.limit("10 per minute")
@limiter.limit("50 per minute", key_func=ip_rate_limit_key)
def register_push_subscription() -> tuple[Response, int]:
    """Bind a browser Push API subscription to the authenticated account."""

    if not _web_push_configuration_ready():
        abort(503, description="Web Push is not configured on this server.")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        abort(400, description="A JSON push subscription is required.")
    subscription = payload.get("subscription", payload)
    if not isinstance(subscription, dict):
        abort(400, description="Push subscription is invalid.")
    keys = subscription.get("keys", {})
    if not isinstance(keys, dict):
        abort(400, description="Push subscription keys are invalid.")
    try:
        stored = notification_service.register_push_subscription(
            current_user.id,
            subscription.get("endpoint"),
            keys.get("p256dh"),
            keys.get("auth"),
            user_agent=request.headers.get("User-Agent", ""),
        )
    except notification_service.NotificationValidationError as exc:
        abort(400, description=str(exc))
    return jsonify({"id": stored.id, "active": True}), 201


@notifications.route("/api/notifications/push-subscriptions", methods=["DELETE"])
@login_required
@limiter.limit("10 per minute")
@limiter.limit("50 per minute", key_func=ip_rate_limit_key)
def revoke_push_subscription() -> Response:
    """Revoke the current browser endpoint for this account."""

    payload = request.get_json(silent=True)
    endpoint = payload.get("endpoint") if isinstance(payload, dict) else None
    try:
        notification_service.revoke_push_subscription(current_user.id, endpoint)
    except notification_service.NotificationNotFoundError as exc:
        abort(404, description=str(exc))
    except notification_service.NotificationValidationError as exc:
        abort(400, description=str(exc))
    return jsonify({"active": False})


@notifications.route("/service-worker.js")
@limiter.exempt
def notification_service_worker() -> Response:
    """Serve the worker at root scope so phone notifications reach every page."""

    response = current_app.send_static_file("js/notification_service_worker.js")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Service-Worker-Allowed"] = "/"
    return response


@notifications.route("/manifest.webmanifest")
@limiter.exempt
def web_app_manifest() -> Response:
    """Serve the installable application's manifest from a stable root URL."""

    response = current_app.send_static_file("manifest.webmanifest")
    response.headers["Cache-Control"] = "public, max-age=3600"
    response.mimetype = "application/manifest+json"
    return response
