from __future__ import annotations

import concurrent.futures
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.cookiejar import CookieJar
from pathlib import Path

from flask import Flask
from pytest import MonkeyPatch, fixture
from werkzeug.serving import make_server

from website import create_app
from website.models import BugReport, User, Watchlist
from website.services import report_service
from website.services import stock_service

from .helpers import (
    DEFAULT_PASSWORD,
    compact_stock,
    create_user,
    email_for,
    registration_data,
)


@fixture
def concurrent_app(tmp_path: Path) -> Iterator[Flask]:
    """Create an application backed by a separate file-based SQLite database."""
    database_path = (tmp_path / "concurrency.db").as_posix()
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path}",
        }
    )
    yield application


@contextmanager
def running_server(app: Flask) -> Iterator[str]:
    """Run the application on a free local port and always stop its server."""
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def authenticated_cookie(base_url: str, name: str) -> str:
    """Log in one test user through HTTP and return the session cookie header."""
    cookie_jar = CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(cookie_jar)
    )
    form = {
        "email": email_for(name),
        "password": DEFAULT_PASSWORD,
    }
    request = urllib.request.Request(
        base_url + "/login",
        data=urllib.parse.urlencode(form).encode(),
    )
    with opener.open(request, timeout=10) as response:
        assert response.status == 200
    return "; ".join(f"{cookie.name}={cookie.value}" for cookie in cookie_jar)


def request_status(
    url: str,
    form: dict[str, str] | None = None,
    cookie: str = "",
) -> int:
    """Send one HTTP request and return either its success or error status."""
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    headers = {"Cookie": cookie} if cookie else {}
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            response.read()
            return response.status
    except urllib.error.HTTPError as error:
        error.read()
        return error.code


def test_public_read_endpoints_handle_concurrent_requests(
    concurrent_app: Flask,
    monkeypatch: MonkeyPatch,
) -> None:
    """Concurrent public reads complete successfully within a baseline window."""
    # it is a Concurrent stress test.
    # we create 60 req, 20 of each of the 3 types.
    # send upto 16 tougher, and check they all are finished within 10 sec
    # and all return a 200 status code
    monkeypatch.setattr(stock_service, "build_compact_summary", compact_stock)
    server = make_server("127.0.0.1", 0, concurrent_app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    paths = ["/status", "/api/predictions", "/api/predictions/summary"] * 20

    def fetch_path(name: str) -> int:
        """Fetch one public path and return its HTTP status code."""
        with urllib.request.urlopen(base_url + name, timeout=10) as response:
            json.loads(response.read().decode("utf-8"))
            return response.status

    started = time.perf_counter()
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as executor:
            statuses = list(executor.map(fetch_path, paths))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    elapsed = time.perf_counter() - started

    assert statuses == [200] * len(paths)
    assert elapsed < 10


def test_invalid_requests_remain_controlled_under_concurrency(
    concurrent_app: Flask,
) -> None:
    """Concurrent malformed requests consistently return HTTP 400, not HTTP 500."""
    server = make_server("127.0.0.1", 0, concurrent_app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/api/stocks/---/history"

    def fetch_invalid(name: str) -> int:
        """Fetch a malformed path and return the controlled error status."""
        try:
            urllib.request.urlopen(name, timeout=10)
        except urllib.error.HTTPError as error:
            error.read()
            return error.code
        return 200

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as executor:
            statuses = list(executor.map(fetch_invalid, [url] * 36))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert statuses == [400] * 36


def test_mixed_valid_and_invalid_requests_remain_independent(
    concurrent_app: Flask,
) -> None:
    """Mixed concurrent traffic preserves each endpoint's expected status."""
    with running_server(concurrent_app) as base_url:
        cases = [
            (base_url + "/status", 200),
            (base_url + "/api/predictions", 200),
            (base_url + "/api/stocks/---/history", 400),
            (base_url + "/api/stocks/AAPL/history?range=invalid", 400),
        ] * 15

        def fetch_case(case: tuple[str, int]) -> tuple[int, int]:
            """Return the actual and expected statuses for one mixed request."""
            url, expected_status = case
            return request_status(url), expected_status

        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as executor:
            results = list(executor.map(fetch_case, cases))

    assert all(actual == expected for actual, expected in results)


def test_different_users_can_add_the_same_stock_concurrently(
    concurrent_app: Flask,
    monkeypatch: MonkeyPatch,
) -> None:
    """Different users can concurrently create independent AAPL watchlist rows."""
    names = [f"Writer{index}" for index in range(6)]
    for name in names:
        create_user(concurrent_app, name)
    monkeypatch.setattr(stock_service, "build_compact_summary", compact_stock)

    with running_server(concurrent_app) as base_url:
        cookies = {
            name: authenticated_cookie(base_url, name)
            for name in names
        }

        def add_for_user(name: str) -> int:
            """Add AAPL for one authenticated user and return the final status."""
            return request_status(
                base_url + "/watchlist/AAPL/add",
                {"next": "dashboard"},
                cookies[name],
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
            statuses = list(executor.map(add_for_user, names))

    assert statuses == [200] * len(names)
    with concurrent_app.app_context():
        assert Watchlist.query.filter_by(stock_symbol="AAPL").count() == len(names)
        assert Watchlist.query.with_entities(Watchlist.user_id).distinct().count() == len(
            names
        )


def test_one_user_can_add_different_stocks_concurrently(
    concurrent_app: Flask,
    monkeypatch: MonkeyPatch,
) -> None:
    """One user can concurrently add several different stocks without lost rows."""
    symbols = ["AAPL", "MSFT", "GOOG", "AMZN", "NVDA", "META"]
    create_user(concurrent_app, "Alice")
    monkeypatch.setattr(stock_service, "build_compact_summary", compact_stock)

    with running_server(concurrent_app) as base_url:
        cookie = authenticated_cookie(base_url, "Alice")

        def add_symbol(symbol: str) -> int:
            """Add one symbol for Alice and return the final HTTP status."""
            return request_status(
                base_url + f"/watchlist/{symbol}/add",
                {"next": "dashboard"},
                cookie,
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
            statuses = list(executor.map(add_symbol, symbols))

    assert statuses == [200] * len(symbols)
    with concurrent_app.app_context():
        saved_symbols = {
            item.stock_symbol
            for item in Watchlist.query.order_by(Watchlist.stock_symbol).all()
        }
        assert saved_symbols == set(symbols)


def test_same_user_adding_same_stock_concurrently_creates_one_row(
    concurrent_app: Flask,
    monkeypatch: MonkeyPatch,
) -> None:
    """Duplicate concurrent additions are idempotent at the database level."""
    create_user(concurrent_app, "Alice")
    monkeypatch.setattr(stock_service, "build_compact_summary", compact_stock)

    with running_server(concurrent_app) as base_url:
        cookie = authenticated_cookie(base_url, "Alice")

        def add_aapl(_attempt: int) -> int:
            """Submit one duplicate AAPL addition and return the final status."""
            return request_status(
                base_url + "/watchlist/AAPL/add",
                {"next": "dashboard"},
                cookie,
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            statuses = list(executor.map(add_aapl, range(12)))

    assert statuses == [200] * 12
    with concurrent_app.app_context():
        assert Watchlist.query.filter_by(stock_symbol="AAPL").count() == 1


def test_duplicate_registration_under_concurrency_creates_one_user(
    concurrent_app: Flask,
) -> None:
    """Concurrent registration with one identity creates exactly one account."""
    with running_server(concurrent_app) as base_url:

        def register_duplicate(_attempt: int) -> int:
            """Submit the same registration data and return its final status."""
            return request_status(
                base_url + "/register",
                registration_data("RaceUser"),
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            statuses = list(executor.map(register_duplicate, range(8)))

    assert statuses.count(200) == 1
    assert statuses.count(409) == 7
    with concurrent_app.app_context():
        assert User.query.filter_by(email=email_for("RaceUser")).count() == 1


def test_duplicate_bug_reports_under_concurrency_are_saved_and_sent_once(
    concurrent_app: Flask,
    monkeypatch: MonkeyPatch,
) -> None:
    """Concurrent reports sharing one key create one row and one email attempt."""
    create_user(concurrent_app, "Alice")
    delivery_count = 0
    delivery_lock = threading.Lock()

    def count_delivery(
        user: object,
        description: str,
        page_url: str,
        user_agent: str,
    ) -> None:
        """Count one mocked email delivery safely across worker threads."""
        nonlocal delivery_count
        with delivery_lock:
            delivery_count += 1

    monkeypatch.setattr(report_service, "send_bug_report", count_delivery)

    with running_server(concurrent_app) as base_url:
        cookie = authenticated_cookie(base_url, "Alice")
        report_form = {
            "description": "The same concurrent bug report.",
            "idempotency_key": "c" * 64,
        }

        def submit_report(_attempt: int) -> int:
            """Submit one copy of the report and return the final status."""
            return request_status(
                base_url + "/reports/bug",
                report_form,
                cookie,
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            statuses = list(executor.map(submit_report, range(10)))

    assert statuses == [200] * 10
    assert delivery_count == 1
    with concurrent_app.app_context():
        assert BugReport.query.filter_by(idempotency_key="c" * 64).count() == 1
