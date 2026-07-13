import json

from flask import Blueprint, Response, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError

from . import db
from .models import Watchlist
from .services import stock_service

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
    filtered_symbols = [
        symbol for symbol in available_symbols if not query or query in symbol
    ]

    return render_template(
        "stocks.html",
        active_page="stocks",
        symbols=filtered_symbols,
        all_symbols=available_symbols,
        query=query,
    )


@views.route("/stocks/search", methods=["POST"])
def stock_search():
    symbol = stock_service.normalize_symbol(request.form.get("symbol", ""))
    if not symbol:
        flash("יש להזין סימול מניה.", "error")
        return redirect(url_for("views.stocks"))

    return redirect(url_for("views.stock_detail", symbol=symbol))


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


@views.route("/status")
def status():
    payload = {"version": "1.0", "status": "OK"}
    return Response(
        json.dumps(payload, ensure_ascii=False),
        mimetype="application/json",
    )


def redirect_after_watchlist_action(symbol):
    if request.form.get("next") == "dashboard":
        return redirect(url_for("views.dashboard"))
    return redirect(url_for("views.stock_detail", symbol=symbol))
