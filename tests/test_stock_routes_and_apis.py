from __future__ import annotations

import pandas as pd
import pytest
from flask import Flask
from flask.testing import FlaskClient
from pytest import MonkeyPatch

from website import db
from website.models import SymbolCatalog
from website.services import stock_service


def history_result(name: str) -> dict[str, object]:
    """Return a deterministic history payload for a stock symbol."""
    return {
        "symbol": name.strip().upper(),
        "range": "1mo",
        "interval": "1d",
        "candles": [
            {
                "date": "2026-07-30",
                "open": 100.0,
                "high": 102.0,
                "low": 99.0,
                "close": 101.0,
                "volume": 1_000,
            }
        ],
    }


def test_history_api_returns_valid_payload(
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """A valid history request returns HTTP 200 and normalized JSON data."""

    def fake_history(symbol: str, period: str, interval: str) -> dict[str, object]:
        payload = history_result(symbol)
        payload["range"] = period
        payload["interval"] = interval
        return payload

    monkeypatch.setattr(stock_service, "history_payload", fake_history)

    response = client.get("/api/stocks/aapl/history?range=1mo&interval=1d")

    assert response.status_code == 200
    assert response.get_json() == history_result("AAPL")


def test_history_api_rejects_invalid_symbol(client: FlaskClient) -> None:
    """A malformed history symbol returns HTTP 400 with an error code."""
    response = client.get("/api/stocks/---/history")

    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_symbol"


@pytest.mark.parametrize(
    ("query", "expected_error"),
    [
        ("range=century&interval=1d", "invalid_range"),
        ("range=1mo&interval=2h", "invalid_interval"),
    ],
)
def test_history_api_rejects_invalid_query_values(
    client: FlaskClient,
    query: str,
    expected_error: str,
) -> None:
    """Unsupported history ranges and intervals return HTTP 400."""
    response = client.get(f"/api/stocks/AAPL/history?{query}")

    assert response.status_code == 400
    assert response.get_json()["error"] == expected_error


def test_history_api_reports_service_failure(
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """An unexpected market-data failure returns HTTP 503 instead of crashing."""

    def fail_history(symbol: str, period: str, interval: str) -> dict[str, object]:
        raise RuntimeError(f"market data unavailable for {symbol}")

    monkeypatch.setattr(stock_service, "history_payload", fail_history)

    response = client.get("/api/stocks/AAPL/history")

    assert response.status_code == 503
    assert response.get_json() == {
        "error": "history_unavailable",
        "symbol": "AAPL",
    }


def test_prediction_endpoints_work_while_live_service_is_disabled(
    client: FlaskClient,
) -> None:
    """Prediction APIs return stable HTTP 200 payloads without network startup."""
    all_predictions = client.get("/api/predictions")
    summary = client.get("/api/predictions/summary")
    symbol = client.get("/api/predictions/AAPL")

    assert all_predictions.status_code == 200
    assert summary.status_code == 200
    assert symbol.status_code == 200
    assert symbol.get_json()["symbol"] == "AAPL"
    assert symbol.get_json()["prediction"] is None


def test_prediction_api_rejects_invalid_symbol(client: FlaskClient) -> None:
    """A malformed prediction symbol returns HTTP 400 and a machine error code."""
    response = client.get("/api/predictions/---")

    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_symbol"


def test_unknown_stock_detail_returns_not_found(
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """A valid but unavailable stock symbol renders an HTTP 404 page."""

    def empty_history(symbol: str, period: str, interval: str) -> dict[str, object]:
        return {
            "symbol": symbol,
            "period": period,
            "interval": interval,
            "candles": [],
            "source": None,
            "error": "unavailable",
        }

    monkeypatch.setattr(stock_service, "fetch_history", empty_history)
    monkeypatch.setattr(
        stock_service,
        "load_local_stock_data",
        lambda symbol: pd.DataFrame(),
    )

    response = client.get("/stocks/ZZZZUNKNOWN")

    assert response.status_code == 404


def test_stock_detail_rejects_malformed_symbol(client: FlaskClient) -> None:
    """A malformed stock-detail path returns HTTP 400."""
    response = client.get("/stocks/---")

    assert response.status_code == 400


def test_stock_search_redirects_valid_symbol(client: FlaskClient) -> None:
    """A valid search form redirects to the normalized stock detail URL."""
    response = client.post("/stocks/search", data={"symbol": " aapl "})

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/stocks/AAPL")


def test_stock_search_supports_company_name_case_insensitively(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A company-name search should resolve its active stock symbol.

    Args:
        app: Isolated Flask application that owns the test database.
        client: Flask test client used to submit both search forms.

    Returns:
        None. The assertions verify POST resolution and GET filtering by name.
    """
    with app.app_context():
        record = db.session.get(SymbolCatalog, "AAPL")
        record.security_name = "Apple Example Incorporated"
        db.session.commit()

    post_response = client.post(
        "/stocks/search",
        data={"symbol": "APPLE EXAMPLE"},
    )
    get_response = client.get("/stocks?q=apple+example")

    assert post_response.status_code == 302
    assert post_response.headers["Location"].endswith("/stocks/AAPL")
    assert get_response.status_code == 200
    assert 'data-stock-symbol="AAPL"' in get_response.get_data(as_text=True)


def test_stock_search_rejects_empty_symbol(client: FlaskClient) -> None:
    """An empty stock search returns HTTP 400."""
    response = client.post("/stocks/search", data={"symbol": ""})

    assert response.status_code == 400
