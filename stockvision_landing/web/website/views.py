import re

from flask import Blueprint, Response, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError

from . import db, limiter
from .models import BugReport, ManagedSymbol, SymbolRequest, Watchlist, utc_now
from .services import database_service
from .services import email_service
from .services import live_prediction_service
from .services import notification_service
from .services import report_service
from .services import stock_service
from .services import symbol_service
from .services.account_email_dispatcher import (
    AccountEmailDispatcher,
    classify_account_email_health,
)

views = Blueprint("views", __name__)
IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[0-9a-f]{64}$")
MAX_WATCHLIST_STOCKS = 20
NOTIFICATION_ERROR_MESSAGES = {
    "invalid_target_price": "מחיר היעד אינו תקין.",
    "invalid_condition_type": "סוג ההתראה אינו תקין.",
    "invalid_position_status": "סטטוס הפוזיציה אינו תקין.",
    "notification_limit_reached": "ניתן להגדיר עד 10 התראות בלבד.",
    "duplicate_notification": "כבר קיימת התראה זהה עבור מניה זו.",
}


@views.route("/")
def home():
    return render_template("home.html", active_page="home")


@views.route("/dashboard")
@login_required
def dashboard():
    favorite_items = (
        Watchlist.query.filter_by(user_id=current_user.id)
        .order_by(Watchlist.created_at.desc())
        .all()
    )
    favorite_stocks = [
        stock_service.build_compact_summary(item.stock_symbol) for item in favorite_items
    ]
    return render_template(
        "dashboard.html",
        active_page="dashboard",
        username=current_user.username,
        favorite_stocks=favorite_stocks,
        available_symbols=stock_service.get_available_symbols(),
    )


@views.route("/stocks")
@limiter.limit("30 per minute")
def stocks() -> str:
    """Render active stocks filtered by a case-insensitive name or symbol query.

    Args:
        None. Search text is read from the optional ``q`` query parameter.

    Returns:
        The rendered stock-list page.
    """
    query = request.args.get("q", "").strip()
    available_symbols = stock_service.get_available_symbols()
    company_names = symbol_service.company_names_for_symbols(available_symbols)
    prediction_service = live_prediction_service.get_live_prediction_service()
    prediction_summary = prediction_service.prediction_summary_snapshot()
    buy_symbols = set(prediction_summary["buy_symbols"])
    display_scores = prediction_summary["display_scores"]
    requested_symbols = set()
    if current_user.is_authenticated:
        requested_symbols = {
            row.symbol
            for row in SymbolRequest.query.filter_by(user_id=current_user.id).all()
        }
    matching_symbols = {
        record.symbol
        for record in symbol_service.search_symbol_catalog(query)
    }
    normalized_query_symbol = symbol_service.normalize_symbol(query)
    if normalized_query_symbol in available_symbols:
        matching_symbols.add(normalized_query_symbol)
    filtered_symbols = [
        symbol
        for symbol in available_symbols
        if not query or symbol in matching_symbols
    ]
    filtered_symbols.sort(
        key=lambda symbol: (
            symbol not in display_scores,
            -display_scores.get(symbol, 0.0),
            symbol,
        )
    )

    return render_template(
        "stocks.html",
        active_page="stocks",
        symbols=filtered_symbols,
        all_symbols=available_symbols,
        buy_symbols=buy_symbols,
        display_scores=display_scores,
        company_names=company_names,
        prediction_summary=prediction_summary,
        requested_symbols=requested_symbols,
        query=query,
    )


@views.route("/stocks/search", methods=["POST"])
@limiter.limit("30 per minute")
def stock_search() -> Response:
    """Resolve a case-insensitive company-name or symbol search submission.

    Args:
        None. Search text is read from the submitted ``symbol`` field.

    Returns:
        A redirect to one exact stock or to the filtered stock-list page.
    """
    raw_query = request.form.get("symbol", "").strip()
    if not raw_query:
        abort(400, description="Stock search text is required.")

    available_symbols = set(stock_service.get_available_symbols())
    normalized_symbol = symbol_service.normalize_symbol(raw_query)
    if (
        symbol_service.is_valid_symbol(normalized_symbol)
        and normalized_symbol in available_symbols
    ):
        return redirect(
            url_for("views.stock_detail", symbol=normalized_symbol)
        )

    matching_symbols = [
        record.symbol
        for record in symbol_service.search_symbol_catalog(raw_query)
        if record.symbol in available_symbols
    ]
    if len(matching_symbols) == 1:
        return redirect(
            url_for("views.stock_detail", symbol=matching_symbols[0])
        )

    return redirect(url_for("views.stocks", q=raw_query))


@views.route("/symbols/request", methods=["POST"])
@login_required
@limiter.limit("10 per hour")
def request_symbol() -> Response:
    """Store a validated request containing both symbol and company name.

    Args:
        None. Symbol and company name are read from the submitted form.

    Returns:
        A redirect to the stock-list page after the request is persisted.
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

    managed = db.session.get(ManagedSymbol, symbol)
    if managed is not None and managed.is_active:
        abort(409, description=f"{symbol} is already available.")

    existing = SymbolRequest.query.filter_by(
        user_id=current_user.id,
        symbol=symbol,
    ).first()
    if existing is not None:
        abort(409, description=f"A request for {symbol} already exists.")

    db.session.add(
        SymbolRequest(
            user_id=current_user.id,
            symbol=symbol,
            company_name=catalog_record.security_name,
        )
    )
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash(f"כבר שלחת בקשה להוספת {symbol}.", "success")
    else:
        flash(f"הבקשה להוספת {symbol} נשלחה למנהלי האתר.", "success")
    return redirect(url_for("views.stocks"))


@views.route("/stocks/<symbol>")
def stock_detail(symbol):
    if not symbol_service.is_valid_symbol(symbol):
        abort(400, description="The stock symbol is invalid.")
    symbol = stock_service.normalize_symbol(symbol)

    selected_range = request.args.get("range", stock_service.DEFAULT_RANGE)
    stock = stock_service.build_stock_context(symbol, selected_range)
    is_favorite = False
    if current_user.is_authenticated:
        is_favorite = (
            Watchlist.query.filter_by(user_id=current_user.id, stock_symbol=symbol).first()
            is not None
        )

    status_code = 404 if stock["error_message"] else 200
    return (
        render_template(
            "stock_detail.html",
            active_page="stocks",
            stock=stock,
            is_favorite=is_favorite,
        ),
        status_code,
    )


@views.route("/stocks/<symbol>/notifications/new")
@login_required
def new_stock_notification(symbol: str) -> str:
    """Render notification settings only for a stock in the user's watchlist.

    The symbol is validated and normalized before the current user's watchlist
    is queried. A user cannot configure a notification for another stock, even
    by opening the notification URL directly. This preview does not persist a
    notification or send email.

    Args:
        symbol: Stock symbol supplied by the notification-settings route.

    Returns:
        Rendered HTML containing the non-persistent notification form.
    """
    if not symbol_service.is_valid_symbol(symbol):
        abort(400, description="The stock symbol is invalid.")
    symbol = stock_service.normalize_symbol(symbol)

    watchlist_item = Watchlist.query.filter_by(
        user_id=current_user.id,
        stock_symbol=symbol,
    ).first()
    if watchlist_item is None:
        abort(
            404,
            description="Notifications require the stock to be in the user's watchlist.",
        )

    return render_template(
        "notification_settings.html",
        active_page="stocks",
        username=current_user.username,
        symbol=watchlist_item.stock_symbol,
    )


@views.route("/stocks/<symbol>/notifications/new", methods=["POST"])
@login_required
@limiter.limit("20 per minute")
def save_stock_notification(symbol: str) -> Response:
    """Persist a one-shot stock-price notification rule for the current user.

    The symbol must already be in the current user's watchlist, mirroring the
    same ownership check as the form-rendering route.

    :param symbol: Stock symbol supplied by the notification-settings route.
    :return: A redirect back to the notification-settings page with a status
        message describing the result.
    """
    if not symbol_service.is_valid_symbol(symbol):
        abort(400, description="The stock symbol is invalid.")
    symbol = stock_service.normalize_symbol(symbol)

    watchlist_item = Watchlist.query.filter_by(
        user_id=current_user.id,
        stock_symbol=symbol,
    ).first()
    if watchlist_item is None:
        abort(
            404,
            description="Notifications require the stock to be in the user's watchlist.",
        )

    try:
        notification_service.create_stock_notification(
            user_id=current_user.id,
            stock_symbol=watchlist_item.stock_symbol,
            target_price=request.form.get("target_price", ""),
            condition_type=request.form.get("condition_type", ""),
            position_status=request.form.get("position_status", ""),
        )
    except notification_service.NotificationValidationError as error:
        flash(
            NOTIFICATION_ERROR_MESSAGES.get(error.code, str(error)),
            "error",
        )
        return redirect(url_for("views.new_stock_notification", symbol=symbol))

    flash("ההתראה נשמרה בהצלחה.", "success")
    return redirect(url_for("views.new_stock_notification", symbol=symbol))


@views.route("/notifications")
@login_required
def notifications() -> str:
    """Render every stock-price notification rule the current user defined.

    Includes rules that have not triggered yet, each shown with its own
    status, so the user can confirm a save even before it fires.

    :param: None. The authenticated user is read from the session.
    :return: Rendered HTML listing all rules, most recently defined first.
    """
    items = notification_service.list_notifications_for_user(current_user.id)
    view_items = [
        {
            "id": item.id,
            "message": (
                notification_service.format_notification_message(item)
                if item.triggered_at is not None
                else notification_service.format_pending_message(item)
            ),
            "is_triggered": item.triggered_at is not None,
            "triggered_at": item.triggered_at,
            "created_at": item.created_at,
            "is_read": item.read_at is not None,
        }
        for item in items
    ]
    return render_template(
        "notifications.html",
        active_page="notifications",
        notifications=view_items,
    )


@views.route("/notifications/<int:notification_id>/read", methods=["POST"])
@login_required
@limiter.limit("60 per minute")
def mark_notification_read(notification_id: int) -> Response:
    """Mark one of the current user's triggered notifications as read.

    :param notification_id: Primary key of the notification to mark read.
    :return: A redirect back to the notifications page. Aborts with HTTP 404
        when the notification does not belong to the current user.
    """
    marked = notification_service.mark_notification_read(
        current_user.id,
        notification_id,
    )
    if not marked:
        abort(404, description="Notification not found for this user.")
    return redirect(url_for("views.notifications"))


@views.route("/api/notifications")
@login_required
@limiter.limit("60 per minute")
def notifications_api() -> Response:
    """Return every notification rule the current user defined as JSON.

    :param: None. The authenticated user is read from the session.
    :return: JSON payload containing all rules (pending and triggered) and
        the unread count of triggered ones.
    """
    items = notification_service.list_notifications_for_user(current_user.id)
    return jsonify(
        {
            "notifications": [
                {
                    "id": item.id,
                    "symbol": item.stock_symbol,
                    "message": (
                        notification_service.format_notification_message(item)
                        if item.triggered_at is not None
                        else notification_service.format_pending_message(item)
                    ),
                    "triggered": item.triggered_at is not None,
                    "triggered_at": (
                        item.triggered_at.isoformat()
                        if item.triggered_at is not None
                        else None
                    ),
                    "read": item.read_at is not None,
                }
                for item in items
            ],
            "unread_count": notification_service.count_unread_notifications(
                current_user.id
            ),
        }
    )


@views.route("/watchlist/<symbol>/add", methods=["POST"])
@login_required
@limiter.limit("30 per minute")
def add_to_watchlist(symbol: str) -> Response:
    """Add a supported stock to the authenticated user's watchlist.

    Args:
        symbol: Stock symbol supplied by the watchlist route.

    Returns:
        A redirect response with a status message describing the result.
    """
    if not symbol_service.is_valid_symbol(symbol):
        abort(400, description="The stock symbol is invalid.")
    symbol = stock_service.normalize_symbol(symbol)

    existing_item = Watchlist.query.filter_by(
        user_id=current_user.id,
        stock_symbol=symbol,
    ).first()
    if existing_item:
        flash("המניה כבר נמצאת במועדפים שלך.", "success")
        return redirect_after_watchlist_action(symbol)

    watchlist_count = Watchlist.query.filter_by(user_id=current_user.id).count()
    if watchlist_count >= MAX_WATCHLIST_STOCKS:
        flash("ניתן לעקוב אחר עד 20 מניות בלבד.", "error")
        return redirect_after_watchlist_action(symbol)

    db.session.add(Watchlist(user_id=current_user.id, stock_symbol=symbol))
    try:
        db.session.commit()
        flash("המניה נוספה למועדפים.", "success")
    except IntegrityError:
        db.session.rollback()
        flash("המניה כבר נמצאת במועדפים שלך.", "success")

    return redirect_after_watchlist_action(symbol)


@views.route("/watchlist/<symbol>/remove", methods=["POST"])
@login_required
@limiter.limit("30 per minute")
def remove_from_watchlist(symbol: str) -> Response:
    """Remove a supported stock from the authenticated user's watchlist.

    This also removes every notification this user holds for the symbol, so
    a removed watchlist stock cannot leave orphaned notification rules
    behind.

    Args:
        symbol: Stock symbol supplied by the watchlist route.

    Returns:
        A redirect response confirming the removal from the watchlist.
    """
    if not symbol_service.is_valid_symbol(symbol):
        abort(400, description="The stock symbol is invalid.")
    symbol = stock_service.normalize_symbol(symbol)
    item = Watchlist.query.filter_by(
        user_id=current_user.id,
        stock_symbol=symbol,
    ).first()
    if item:
        db.session.delete(item)
        notification_service.delete_notifications_for_user_symbol(
            current_user.id,
            symbol,
        )
        db.session.commit()
        flash("המניה הוסרה מהמועדפים.", "success")
    else:
        abort(404, description="The stock is not in this user's watchlist.")

    return redirect_after_watchlist_action(symbol)


@views.route("/api/stocks/<symbol>/history")
@limiter.limit("60 per minute")
def stock_history_api(symbol):
    period = request.args.get("range", "1mo")
    interval = request.args.get("interval", "1d")
    if not symbol_service.is_valid_symbol(symbol):
        return jsonify({"error": "invalid_symbol"}), 400
    symbol = stock_service.normalize_symbol(symbol)
    if period not in stock_service.VALID_RANGES:
        return jsonify({"error": "invalid_range"}), 400
    if interval not in stock_service.VALID_INTERVALS:
        return jsonify({"error": "invalid_interval"}), 400
    try:
        payload = stock_service.history_payload(symbol, period, interval)
    except Exception:
        current_app.logger.exception("Stock history lookup failed for %s", symbol)
        return jsonify({"error": "history_unavailable", "symbol": symbol}), 503
    return jsonify(payload)


@views.route("/api/predictions")
@limiter.limit("60 per minute")
def live_predictions_api():
    service = live_prediction_service.get_live_prediction_service()
    return jsonify(service.all_predictions_snapshot())


@views.route("/api/predictions/summary")
@limiter.limit("60 per minute")
def live_prediction_summary_api():
    service = live_prediction_service.get_live_prediction_service()
    return jsonify(service.prediction_summary_snapshot())


@views.route("/api/predictions/<symbol>")
@limiter.limit("60 per minute")
def live_symbol_prediction_api(symbol):
    if not symbol_service.is_valid_symbol(symbol):
        return jsonify({"error": "invalid_symbol"}), 400
    symbol = stock_service.normalize_symbol(symbol)
    service = live_prediction_service.get_live_prediction_service()
    return jsonify(
        {
            "symbol": symbol,
            "status": service.status_snapshot(),
            "prediction": service.symbol_snapshot(symbol),
        }
    )


@views.route("/reports/bug", methods=["POST"])
@login_required
@limiter.limit("3 per 10 minutes")
def report_bug():
    description = request.form.get("description", "").strip()
    page_url = request.form.get("page_url", "").strip()
    idempotency_key = request.form.get("idempotency_key", "").strip().lower()

    if len(description) < 10:
        abort(400, description="The bug report must contain at least 10 characters.")

    if len(description) > 4000:
        abort(413, description="The bug report exceeds 4000 characters.")

    if not IDEMPOTENCY_KEY_PATTERN.fullmatch(idempotency_key):
        abort(400, description="A valid bug-report idempotency key is required.")

    existing_report = BugReport.query.filter_by(
        idempotency_key=idempotency_key,
    ).first()
    if existing_report is not None:
        flash("This bug report was already submitted.", "success")
        return redirect_after_report()

    bug_report = BugReport(
        user_id=current_user.id,
        idempotency_key=idempotency_key,
        description=description,
        page_url=page_url[:2048],
        user_agent=request.headers.get("User-Agent", "")[:512],
    )
    db.session.add(bug_report)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        if BugReport.query.filter_by(idempotency_key=idempotency_key).first() is not None:
            flash("This bug report was already submitted.", "success")
            return redirect_after_report()
        raise

    try:
        report_service.send_bug_report(
            current_user,
            description,
            bug_report.page_url,
            bug_report.user_agent,
        )
    except report_service.ReportConfigurationError:
        bug_report.delivery_status = "configuration_failed"
        db.session.commit()
        abort(503, description="Bug-report email is not configured.")
    except report_service.ReportDeliveryError:
        bug_report.delivery_status = "delivery_failed"
        db.session.commit()
        abort(502, description="Bug-report email delivery failed.")
    else:
        bug_report.delivery_status = "delivered"
        bug_report.delivered_at = utc_now()
        db.session.commit()
        flash("הדיווח נשלח. תודה שעזרת לשפר את StockVision.", "success")

    return redirect_after_report()


@views.route("/health/live")
@limiter.exempt
def liveness_status() -> Response:
    """Report whether the Flask process can answer HTTP requests.

    Args:
        None.

    Returns:
        An uncached HTTP 200 response independent of prediction readiness.
    """
    response = jsonify({"version": "1.2", "status": "ALIVE"})
    response.headers["Cache-Control"] = "no-store"
    return response


@views.route("/status")
@limiter.exempt
def status() -> Response:
    """Report database, email-worker, and live-prediction readiness.

    Args:
        None.

    Returns:
        An uncached readiness response. HTTP 200 means every required component
        is ready; HTTP 503 means a required component is starting or unhealthy.
    """
    service = current_app.extensions["live_prediction_service"]
    prediction_status = service.status_snapshot()
    predictions_enabled = bool(current_app.config["LIVE_PREDICTIONS_ENABLED"])
    health = live_prediction_service.classify_live_prediction_health(
        predictions_enabled,
        prediction_status,
    )
    database_health = database_service.check_database_health()
    dispatcher = current_app.extensions.get("account_email_dispatcher")
    email_worker_alive = bool(
        isinstance(dispatcher, AccountEmailDispatcher)
        and dispatcher.is_running
    )
    email_required = bool(current_app.config["EMAIL_VERIFICATION_REQUIRED"])
    email_configured = email_service.smtp_configuration_is_ready()
    email_health = classify_account_email_health(
        email_required,
        email_configured,
        email_worker_alive,
    )
    prediction_status["enabled"] = predictions_enabled
    prediction_status["health"] = health.component_health
    if not predictions_enabled:
        prediction_status["phase"] = "disabled"
        prediction_status["message"] = (
            "Live prediction refresh is intentionally disabled."
        )

    required_dependency_failed = not (
        database_health.ready and email_health.ready
    )
    payload = {
        "version": "1.2",
        "status": "ERROR" if required_dependency_failed else health.overall_status,
        "ready": False if required_dependency_failed else health.ready,
        "database": {
            "health": database_health.health,
            "ready": database_health.ready,
        },
        "account_email": {
            "configured": email_configured,
            "health": email_health.health,
            "required": email_required,
            "worker_alive": email_worker_alive,
        },
        "live_predictions": prediction_status,
    }
    response = jsonify(payload)
    response.status_code = 503 if required_dependency_failed else health.http_status
    response.headers["Cache-Control"] = "no-store"
    if response.status_code == 503:
        response.headers["Retry-After"] = "5"
    return response


def redirect_after_watchlist_action(symbol):
    if request.form.get("next") == "dashboard":
        return redirect(url_for("views.dashboard"))
    return redirect(url_for("views.stock_detail", symbol=symbol))


def redirect_after_report():
    next_path = request.form.get("next", "")
    if next_path.startswith("/") and not next_path.startswith("//"):
        return redirect(next_path)
    return redirect(url_for("views.home"))
