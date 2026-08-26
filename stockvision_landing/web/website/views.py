import re
from datetime import datetime

from flask import Blueprint, Response, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from . import db, ip_rate_limit_key, limiter
from .models import BugReport, ManagedSymbol, SymbolRequest, User, Watchlist, utc_now
from .services import database_service
from .services import email_service
from .services import forum_video_service
from .services import human_verification_service
from .services import home_market_service
from .services import live_prediction_service
from .services import market_content_service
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
MAX_OPEN_BUG_REPORTS = 5


@views.route("/")
@limiter.limit("120 per minute")
def home() -> str:
    """Render the public home page with cached, allowlisted real market data.

    Live provider access defaults off for isolated tests and on for normal
    runtime. Provider failures are represented by the service's stale or
    unavailable context, so the public page remains usable without displaying
    fabricated financial values.

    :return: Rendered home page with its real-data presentation context.
    """
    market_data_enabled = current_app.config.get(
        "HOME_MARKET_DATA_ENABLED",
        not current_app.testing,
    )
    if market_data_enabled:
        market_snapshot = home_market_service.get_home_market_snapshot()
    else:
        market_snapshot = home_market_service.unavailable_home_market_snapshot()
    return render_template(
        "home.html",
        active_page="home",
        market=market_snapshot,
    )


@views.get("/market-overview")
@limiter.limit("30 per minute")
@limiter.limit("120 per minute", key_func=ip_rate_limit_key)
def market_overview() -> str:
    """Render the proposal market overview with real cached sources only.

    Yahoo market history supplies the index/Bitcoin/VIX cards and Yahoo Finance
    search supplies bounded headlines. Each provider fails independently to a
    clearly labeled unavailable or stale state, so the page never substitutes
    fabricated financial content.

    :return: Rendered public market and news overview page.
    """
    market = (
        home_market_service.get_home_market_snapshot()
        if current_app.config.get("HOME_MARKET_DATA_ENABLED", not current_app.testing)
        else home_market_service.unavailable_home_market_snapshot()
    )
    news = (
        market_content_service.get_market_news_snapshot()
        if current_app.config.get("MARKET_NEWS_ENABLED", not current_app.testing)
        else market_content_service.unavailable_market_news_snapshot()
    )
    return render_template(
        "market_overview.html",
        active_page="market",
        market=market,
        news=news,
    )


@views.route("/dashboard")
@login_required
@limiter.limit("60 per minute")
def dashboard() -> str:
    """Render the authenticated user's watchlist dashboard.

    Returns:
        The dashboard page with compact summaries for the user's saved stocks.
    """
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
            for row in SymbolRequest.query.filter_by(
                user_id=current_user.id,
                status="pending",
            ).all()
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
@limiter.limit("50 per hour", key_func=ip_rate_limit_key)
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
    if existing is not None and existing.status == "pending":
        abort(409, description=f"A request for {symbol} already exists.")

    if existing is None:
        db.session.add(SymbolRequest(
            user_id=current_user.id,
            symbol=symbol,
            company_name=catalog_record.security_name,
        ))
    else:
        existing.company_name = catalog_record.security_name
        existing.status = "pending"
        existing.resolution_note = None
        existing.resolved_at = None
        existing.updated_at = utc_now()
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash(f"כבר שלחת בקשה להוספת {symbol}.", "success")
    except SQLAlchemyError:
        db.session.rollback()
        abort(503, description="The symbol request could not be saved.")
    else:
        flash(f"הבקשה להוספת {symbol} נשלחה למנהלי האתר.", "success")
    return redirect(url_for("views.stocks"))


@views.route("/stocks/<symbol>")
@limiter.limit("60 per minute")
def stock_detail(symbol: str) -> tuple[str, int]:
    """Render one active stock or a controlled unavailable result.

    Args:
        symbol: Route symbol to validate and normalize before provider access.

    Returns:
        The rendered stock-detail page and its HTTP status code.
    """
    if not symbol_service.is_valid_symbol(symbol):
        abort(400, description="The stock symbol is invalid.")
    symbol = stock_service.normalize_symbol(symbol)
    managed = db.session.get(ManagedSymbol, symbol)
    if managed is None or not managed.is_active:
        abort(404, description="The stock is not active on this site.")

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

@views.route("/watchlist/<symbol>/add", methods=["POST"])
@login_required
@limiter.limit("30 per minute")
@limiter.limit("150 per minute", key_func=ip_rate_limit_key)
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
    managed = db.session.get(ManagedSymbol, symbol)
    if managed is None or not managed.is_active:
        abort(404, description="The stock is not active on this site.")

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
@limiter.limit("150 per minute", key_func=ip_rate_limit_key)
def remove_from_watchlist(symbol: str) -> Response:
    """Remove a supported stock from the authenticated user's watchlist.

    Price rules are independent of watchlists and therefore remain active.

    Args:
        symbol: Stock symbol supplied by the watchlist route.

    Returns:
        A redirect response confirming the removal from the watchlist.
    """
    if not symbol_service.is_valid_symbol(symbol):
        abort(400, description="The stock symbol is invalid.")
    symbol = stock_service.normalize_symbol(symbol)
    managed = db.session.get(ManagedSymbol, symbol)
    if managed is None or not managed.is_active:
        return jsonify({"error": "inactive_symbol", "symbol": symbol}), 404
    item = Watchlist.query.filter_by(
        user_id=current_user.id,
        stock_symbol=symbol,
    ).first()
    if item:
        db.session.delete(item)
        db.session.commit()
        flash("המניה הוסרה מהמועדפים.", "success")
    else:
        abort(404, description="The stock is not in this user's watchlist.")

    return redirect_after_watchlist_action(symbol)


@views.route("/api/stocks/<symbol>/history")
@limiter.limit("60 per minute")
def stock_history_api(symbol: str) -> Response:
    """Return validated historical market data for one active stock.

    Args:
        symbol: Route symbol whose range and interval query are requested.

    Returns:
        A JSON history payload or a defined 400, 404, or 503 error response.
    """
    period = request.args.get("range", "1mo")
    interval = request.args.get("interval", "1d")
    if not symbol_service.is_valid_symbol(symbol):
        return jsonify({"error": "invalid_symbol"}), 400
    symbol = stock_service.normalize_symbol(symbol)
    managed = db.session.get(ManagedSymbol, symbol)
    if managed is None or not managed.is_active:
        return jsonify({"error": "inactive_symbol", "symbol": symbol}), 404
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
def live_predictions_api() -> Response:
    """Return the current prediction snapshot for every managed symbol.

    Returns:
        A JSON mapping containing all currently published predictions.
    """
    service = live_prediction_service.get_live_prediction_service()
    return jsonify(service.all_predictions_snapshot())


@views.route("/api/predictions/summary")
@limiter.limit("60 per minute")
def live_prediction_summary_api() -> Response:
    """Return the current aggregate prediction-service summary.

    Returns:
        A JSON status and signal summary suitable for lightweight polling.
    """
    service = live_prediction_service.get_live_prediction_service()
    return jsonify(service.prediction_summary_snapshot())


@views.route("/api/predictions/<symbol>")
@limiter.limit("60 per minute")
def live_symbol_prediction_api(symbol: str) -> Response:
    """Return prediction state for one validated active symbol.

    Args:
        symbol: Route symbol to validate and normalize before lookup.

    Returns:
        A JSON prediction payload or a defined 400 or 404 error response.
    """
    if not symbol_service.is_valid_symbol(symbol):
        return jsonify({"error": "invalid_symbol"}), 400
    symbol = stock_service.normalize_symbol(symbol)
    managed = db.session.get(ManagedSymbol, symbol)
    if managed is None or not managed.is_active:
        return jsonify({"error": "inactive_symbol", "symbol": symbol}), 404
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
@limiter.limit("20 per 10 minutes", key_func=ip_rate_limit_key)
def report_bug() -> Response:
    """Validate, persist, and email one authenticated support request.

    Form values are type-checked before string operations. The description is
    stored and delivered only as plain text, bounded to 10-4000 characters,
    and protected by both CSRF and the route's per-user rate limit.

    :return: A local redirect after successful delivery, or a defined HTTP
        400/413/502/503 response for validation, delivery, or storage failure.
    """
    raw_description = request.form.get("description", "")
    raw_page_url = request.form.get("page_url", "")
    raw_idempotency_key = request.form.get("idempotency_key", "")
    if not isinstance(raw_description, str):
        abort(400, description="The bug report must be plain text.")
    if not isinstance(raw_page_url, str):
        abort(400, description="The bug-report page URL must be text.")
    if not isinstance(raw_idempotency_key, str):
        abort(400, description="The bug-report idempotency key must be text.")

    description = raw_description.strip()
    page_url = raw_page_url.strip()
    idempotency_key = raw_idempotency_key.strip().lower()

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
        flash("הפנייה הזו כבר נשלחה.", "success")
        return redirect_after_report()

    _enforce_open_bug_report_quota(current_user.id)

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
            flash("הפנייה הזו כבר נשלחה.", "success")
            return redirect_after_report()
        abort(503, description="The bug report could not be saved.")
    except SQLAlchemyError:
        db.session.rollback()
        abort(503, description="The bug report could not be saved.")

    try:
        report_service.send_bug_report(
            current_user,
            description,
            bug_report.page_url,
            bug_report.user_agent,
        )
    except report_service.ReportConfigurationError:
        _commit_bug_report_delivery_status(bug_report, "configuration_failed")
        abort(503, description="Bug-report email is not configured.")
    except report_service.ReportDeliveryError:
        _commit_bug_report_delivery_status(bug_report, "delivery_failed")
        abort(502, description="Bug-report email delivery failed.")
    else:
        _commit_bug_report_delivery_status(
            bug_report,
            "delivered",
            delivered_at=utc_now(),
        )
        flash("הדיווח נשלח. תודה שעזרת לשפר את StockVision.", "success")

    return redirect_after_report()


def _enforce_open_bug_report_quota(user_id: int) -> None:
    """Lock one reporter and reject a sixth simultaneously open request.

    The database-backed count remains authoritative across web replicas. The
    user row lock serializes concurrent submissions on PostgreSQL, while fixed
    records remain in history without consuming an open-request slot.

    :param user_id: Authenticated reporter identifier to lock and count.
    :return: Nothing when another support request may be created.
    """
    try:
        locked_user = db.session.execute(
            select(User).where(User.id == user_id).with_for_update()
        ).scalar_one_or_none()
        open_count = (
            BugReport.query.filter(
                BugReport.user_id == user_id,
                BugReport.fixed.is_(None),
            ).count()
        )
    except SQLAlchemyError:
        db.session.rollback()
        abort(503, description="The support-request quota could not be checked.")
    if locked_user is None:
        db.session.rollback()
        abort(401, description="The reporting user no longer exists.")
    if open_count >= MAX_OPEN_BUG_REPORTS:
        db.session.rollback()
        abort(
            409,
            description=(
                f"A user may have at most {MAX_OPEN_BUG_REPORTS} open "
                "support requests."
            ),
        )


def _commit_bug_report_delivery_status(
    bug_report: BugReport,
    delivery_status: str,
    *,
    delivered_at: datetime | None = None,
) -> None:
    """Persist the outcome of one synchronous report-email attempt.

    :param bug_report: Previously committed support request being updated.
    :param delivery_status: Controlled delivery status stored for operations.
    :param delivered_at: Successful delivery timestamp, otherwise ``None``.
    :return: Nothing after the status commits.
    """
    bug_report.delivery_status = delivery_status
    bug_report.delivered_at = delivered_at
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        abort(503, description="The bug-report delivery result could not be saved.")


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
    """Report readiness for every required application dependency.

    :return: An uncached response. HTTP 200 means every required component is
        ready; HTTP 503 means a component is starting, unhealthy, or locally
        misconfigured.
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
    human_verification_required = (
        human_verification_service.turnstile_is_enabled()
    )
    human_verification_configured = (
        human_verification_service.turnstile_settings_are_configured()
    )
    human_verification_ready = (
        not human_verification_required or human_verification_configured
    )
    video_scanner = forum_video_service.video_scanner_health()
    prediction_status["enabled"] = predictions_enabled
    prediction_status["health"] = health.component_health
    if not predictions_enabled:
        prediction_status["phase"] = "disabled"
        prediction_status["message"] = (
            "Live prediction refresh is intentionally disabled."
        )

    required_dependency_failed = not (
        database_health.ready
        and email_health.ready
        and human_verification_ready
        and video_scanner.ready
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
        "human_verification": {
            "configured": human_verification_configured,
            "health": (
                "optional"
                if not human_verification_required
                else (
                    "healthy"
                    if human_verification_ready
                    else "configuration_error"
                )
            ),
            "provider": "cloudflare_turnstile",
            "required": human_verification_required,
            "ready": human_verification_ready,
        },
        "forum_video_antivirus": {
            "configured": video_scanner.configured,
            "health": video_scanner.health,
            "provider": "clamav",
            "required": video_scanner.required,
            "ready": video_scanner.ready,
        },
        "live_predictions": prediction_status,
    }
    response = jsonify(payload)
    response.status_code = 503 if required_dependency_failed else health.http_status
    response.headers["Cache-Control"] = "no-store"
    if response.status_code == 503:
        response.headers["Retry-After"] = "5"
    return response


def redirect_after_watchlist_action(symbol: str) -> Response:
    """Redirect a completed watchlist mutation to an allowed local page.

    Args:
        symbol: Normalized stock symbol used by the stock-detail fallback.

    Returns:
        A local redirect to the dashboard or the selected stock detail page.
    """
    if request.form.get("next") == "dashboard":
        return redirect(url_for("views.dashboard"))
    return redirect(url_for("views.stock_detail", symbol=symbol))


def redirect_after_report() -> Response:
    """Redirect a completed report only to a local path.

    :return: A safe redirect to the requested local page or the home page.
    """
    next_path = request.form.get("next", "")
    if (
        isinstance(next_path, str)
        and next_path.startswith("/")
        and not next_path.startswith("//")
    ):
        return redirect(next_path)
    return redirect(url_for("views.home"))
