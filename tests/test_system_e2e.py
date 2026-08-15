from __future__ import annotations

import threading
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar

from flask import Flask
from pytest import MonkeyPatch
from werkzeug.serving import make_server

from website.services import stock_service

from .helpers import compact_stock, registration_data


def stock_page_context(
    name: str,
    period: str = "1mo",
) -> dict[str, object]:
    """Return deterministic stock-detail content for the system test."""
    symbol = name.strip().upper()
    return {
        "symbol": symbol,
        "company_name": f"{symbol} Test Company",
        "is_local_symbol": True,
        "available_symbols": [symbol],
        "range": period,
        "interval": "1d",
        "range_options": [],
        "candles": [],
        "chart_html": "",
        "price": {
            "display": "$100.00",
            "last_updated": "2026-07-30",
            "change_class": "positive",
            "change_display": "+1.00 (+1.00%)",
            "volume_display": "1K",
        },
        "model_results": [],
        "prediction_status": {"message": "Disabled for system tests."},
        "indicators": {},
        "indicator_sections": [],
        "fibonacci_signal": {},
        "data_source": "system-test",
        "data_notice": None,
        "error_message": None,
    }


def test_complete_user_journey_over_real_http(
    app: Flask,
    monkeypatch: MonkeyPatch,
) -> None:
    """A real HTTP client completes registration, watchlist, and logout flows."""
    monkeypatch.setattr(stock_service, "build_compact_summary", compact_stock)
    monkeypatch.setattr(stock_service, "build_stock_context", stock_page_context)

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(CookieJar())
    )

    def open_path(
        name: str,
        form: dict[str, str] | None = None,
    ) -> tuple[int, str, str]:
        """Open a local application path and return status, URL, and HTML."""
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        request = urllib.request.Request(base_url + name, data=data)
        with opener.open(request, timeout=10) as response:
            return (
                response.status,
                response.geturl(),
                response.read().decode("utf-8"),
            )

    try:
        register_status, _, _ = open_path(
            "/register",
            registration_data("JourneyUser"),
        )
        stocks_status, _, stocks_html = open_path("/stocks")
        detail_status, _, detail_html = open_path("/stocks/AAPL")
        add_status, _, _ = open_path("/watchlist/AAPL/add", {})
        dashboard_status, _, dashboard_html = open_path("/dashboard")
        remove_status, _, removed_dashboard_html = open_path(
            "/watchlist/AAPL/remove",
            {"next": "dashboard"},
        )
        logout_status, _, _ = open_path("/logout", {})
        protected_status, protected_url, _ = open_path("/dashboard")

        assert register_status == 200
        assert stocks_status == 200
        assert "AAPL" in stocks_html
        assert detail_status == 200
        assert "AAPL Test Company" in detail_html
        assert add_status == 200
        assert dashboard_status == 200
        assert "AAPL Test Company" in dashboard_html
        assert remove_status == 200
        assert "AAPL Test Company" not in removed_dashboard_html
        assert logout_status == 200
        assert protected_status == 200
        assert "/login" in protected_url
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_system_returns_bad_request_for_invalid_api_input(app: Flask) -> None:
    """The running HTTP server returns HTTP 400 for malformed API input."""
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/api/stocks/---/history"

    try:
        try:
            urllib.request.urlopen(url, timeout=10)
        except urllib.error.HTTPError as error:
            assert error.code == 400
            assert b"invalid_symbol" in error.read()
        else:
            raise AssertionError("The malformed API request unexpectedly succeeded.")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
