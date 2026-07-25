import json

from flask import Blueprint, Response, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError

from . import db
from .models import ManagedSymbol, SymbolRequest, Watchlist
from .services import live_prediction_service
from .services import report_service
from .services import stock_service
from .services import symbol_service

views = Blueprint("views", __name__)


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
def stocks():
    query = stock_service.normalize_symbol(request.args.get("q", ""))
    available_symbols = stock_service.get_available_symbols()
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
    filtered_symbols = [
        symbol for symbol in available_symbols if not query or query in symbol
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
        prediction_summary=prediction_summary,
        requested_symbols=requested_symbols,
        query=query,
    )


@views.route("/stocks/search", methods=["POST"])
def stock_search():
    symbol = stock_service.normalize_symbol(request.form.get("symbol", ""))
    if not symbol:
        flash("יש להזין סימול מניה.", "error")
        return redirect(url_for("views.stocks"))

    return redirect(url_for("views.stock_detail", symbol=symbol))


@views.route("/symbols/request", methods=["POST"])
@login_required
def request_symbol():
    symbol = symbol_service.normalize_symbol(request.form.get("symbol", ""))
    if not symbol_service.is_valid_symbol(symbol):
        flash("יש להזין סימול תקין באורך של עד 16 תווים.", "error")
        return redirect(url_for("views.stocks"))

    managed = db.session.get(ManagedSymbol, symbol)
    if managed is not None and managed.is_active:
        flash(f"{symbol} כבר זמין באתר.", "success")
        return redirect(url_for("views.stocks"))

    existing = SymbolRequest.query.filter_by(
        user_id=current_user.id,
        symbol=symbol,
    ).first()
    if existing is not None:
        flash(f"כבר שלחת בקשה להוספת {symbol}.", "success")
        return redirect(url_for("views.stocks"))

    db.session.add(SymbolRequest(user_id=current_user.id, symbol=symbol))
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
    symbol = stock_service.normalize_symbol(symbol)
    if not symbol:
        flash("סימול המניה אינו תקין.", "error")
        return redirect(url_for("views.stocks"))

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
def add_to_watchlist(symbol):
    symbol = stock_service.normalize_symbol(symbol)
    if not symbol:
        flash("סימול המניה אינו תקין.", "error")
        return redirect(url_for("views.stocks"))

    existing_item = Watchlist.query.filter_by(
        user_id=current_user.id,
        stock_symbol=symbol,
    ).first()
    if existing_item:
        flash("המניה כבר נמצאת במועדפים שלך.", "success")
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
def remove_from_watchlist(symbol):
    symbol = stock_service.normalize_symbol(symbol)
    item = Watchlist.query.filter_by(
        user_id=current_user.id,
        stock_symbol=symbol,
    ).first()
    if item:
        db.session.delete(item)
        db.session.commit()
        flash("המניה הוסרה מהמועדפים.", "success")
    else:
        flash("המניה לא נמצאה במועדפים שלך.", "error")

    return redirect_after_watchlist_action(symbol)


@views.route("/api/stocks/<symbol>/history")
def stock_history_api(symbol):
    period = request.args.get("range", "1mo")
    interval = request.args.get("interval", "1d")
    return jsonify(stock_service.history_payload(symbol, period, interval))


@views.route("/api/predictions")
def live_predictions_api():
    service = live_prediction_service.get_live_prediction_service()
    return jsonify(service.all_predictions_snapshot())


@views.route("/api/predictions/summary")
def live_prediction_summary_api():
    service = live_prediction_service.get_live_prediction_service()
    return jsonify(service.prediction_summary_snapshot())


@views.route("/api/predictions/<symbol>")
def live_symbol_prediction_api(symbol):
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
def report_bug():
    description = request.form.get("description", "").strip()
    page_url = request.form.get("page_url", "").strip()

    if len(description) < 10:
        flash("יש לתאר את הבאג בכמה מילים כדי שנוכל לטפל בו.", "error")
        return redirect_after_report()

    if len(description) > 4000:
        flash("הדיווח ארוך מדי. נסה לקצר אותו מעט.", "error")
        return redirect_after_report()

    try:
        report_service.send_bug_report(
            current_user,
            description,
            page_url,
            request.headers.get("User-Agent", ""),
        )
    except report_service.ReportConfigurationError:
        flash("מערכת הדיווחים עדיין לא מוגדרת לשליחת אימייל.", "error")
    except report_service.ReportDeliveryError:
        flash("לא הצלחנו לשלוח את הדיווח כרגע. נסה שוב מאוחר יותר.", "error")
    else:
        flash("הדיווח נשלח. תודה שעזרת לשפר את StockVision.", "success")

    return redirect_after_report()


@views.route("/status")
def status():
    prediction_status = (
        live_prediction_service.get_live_prediction_service().status_snapshot()
    )
    payload = {
        "version": "1.1",
        "status": "OK",
        "live_predictions": prediction_status,
    }
    return Response(
        json.dumps(payload, ensure_ascii=False),
        mimetype="application/json",
    )


def redirect_after_watchlist_action(symbol):
    if request.form.get("next") == "dashboard":
        return redirect(url_for("views.dashboard"))
    return redirect(url_for("views.stock_detail", symbol=symbol))


def redirect_after_report():
    next_path = request.form.get("next", "")
    if next_path.startswith("/") and not next_path.startswith("//"):
        return redirect(next_path)
    return redirect(url_for("views.home"))
