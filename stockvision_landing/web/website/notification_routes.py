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

from . import limiter
from .models import ManagedSymbol, StockNotification
from .services import notification_service, symbol_service


notifications = Blueprint("notifications", __name__)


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
    """List every one of the signed-in user's active price rules, across
    all stocks, in one place. Before this route existed, seeing "my
    notifications" required visiting each stock's own page individually
    and checking the per-stock rule list there - there was no single view
    of everything a user had configured.
    :return: The rendered overview page.
    """
    rules = (
        StockNotification.query.filter_by(
            user_id=current_user.id,
            triggered_at=None,
        )
        .order_by(StockNotification.stock_symbol.asc(), StockNotification.condition_type.asc())
        .all()
    )
    return render_template(
        "notifications_overview.html",
        active_page="notifications",
        rules=rules,
        notification_count=len(rules),
        notification_limit=notification_service.MAX_STOCK_NOTIFICATIONS,
    )


@notifications.route("/notifications/stocks/<symbol>/new", methods=["GET", "POST"])
@login_required
@limiter.limit("30 per minute")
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
    except notification_service.DuplicateStockNotificationError as exc:
        return _render_stock_notification_form(symbol, error=str(exc), status=409)
    except notification_service.StockNotificationLimitError as exc:
        return _render_stock_notification_form(symbol, error=str(exc), status=409)
    except notification_service.WebPushUnavailableError as exc:
        return _render_stock_notification_form(symbol, error=str(exc), status=422)
    except notification_service.NotificationValidationError as exc:
        return _render_stock_notification_form(symbol, error=str(exc), status=400)
    flash("ההתראה נשמרה בהצלחה.", "success")
    return redirect(url_for("views.stock_detail", symbol=symbol))


@notifications.route("/notifications/stocks/<int:notification_id>/delete", methods=["POST"])
@login_required
@limiter.limit("30 per minute")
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
