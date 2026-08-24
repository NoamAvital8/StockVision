"""Real, cached, and fail-soft homepage market-data regression tests."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
from types import SimpleNamespace

import pandas as pd
import pytest
from flask import Flask
from flask.testing import FlaskClient

from website.services import home_market_service
from website import views


PROJECT_ROOT = Path(__file__).resolve().parents[1]
HOME_TEMPLATE_PATH = (
    PROJECT_ROOT
    / "stockvision_landing"
    / "web"
    / "website"
    / "templates"
    / "home.html"
)
STYLE_PATH = (
    PROJECT_ROOT
    / "stockvision_landing"
    / "web"
    / "website"
    / "static"
    / "css"
    / "style.css"
)


@pytest.fixture(autouse=True)
def isolate_home_market_cache() -> Iterator[None]:
    """Clear module cache before and after every homepage market test.

    :return: Iterator yielding once while one test owns isolated cache state.
    """
    home_market_service.clear_home_market_cache()
    yield
    home_market_service.clear_home_market_cache()


def build_provider_batch(
    *,
    omitted_tickers: set[str] | None = None,
    invalid_close_tickers: set[str] | None = None,
) -> pd.DataFrame:
    """Build deterministic ticker-first history matching yfinance's contract.

    :param omitted_tickers: Allowlisted tickers excluded from the response.
    :param invalid_close_tickers: Tickers whose close values are all malformed.
    :return: MultiIndex provider frame containing 45 daily rows per included
        instrument.
    """
    omitted = omitted_tickers or set()
    invalid = invalid_close_tickers or set()
    index = pd.date_range(
        end=pd.Timestamp.now(tz="UTC").normalize(),
        periods=45,
        freq="D",
    )
    columns: dict[tuple[str, str], list[object]] = {}
    for ticker_index, ticker in enumerate(home_market_service.HOME_TICKERS):
        if ticker in omitted:
            continue
        base = 100.0 + ticker_index * 1_000.0
        closes: list[object] = [
            base + row_index * 2.0 + (row_index % 3) * 0.25
            for row_index in range(len(index))
        ]
        if ticker in invalid:
            closes = ["not-a-number"] * len(index)
        columns[(ticker, "Close")] = closes
        columns[(ticker, "Volume")] = [
            1_000_000.0 + ticker_index * 10_000.0 + row_index * 1_000.0
            for row_index in range(len(index))
        ]
    return pd.DataFrame(columns, index=index)


def available_prediction() -> dict[str, object]:
    """Return one deterministic model result without reading worker state.

    :return: Complete real-prediction-shaped template context for service tests.
    """
    return {
        "available": True,
        "state": "fresh",
        "is_stale": False,
        "signal": "BUY",
        "label": "קנייה",
        "signal_class": "positive",
        "confidence": 0.61,
        "confidence_pct": 61.0,
        "confidence_display": "61.0%",
        "confidence_angle": 219.6,
        "generated_at": "2026-08-24T09:00:00+00:00",
        "generated_at_display": "24/08/2026 12:00",
    }


def install_batch_provider(
    monkeypatch: pytest.MonkeyPatch,
    batch: pd.DataFrame,
    calls: list[dict[str, object]],
) -> None:
    """Replace yfinance with a call-capturing deterministic batch provider.

    :param monkeypatch: Pytest helper replacing the imported provider module.
    :param batch: Frame returned for every provider call.
    :param calls: Mutable list receiving the exact download keyword arguments.
    :return: Nothing.
    """

    def fake_download(**kwargs: object) -> pd.DataFrame:
        """Capture one batch request and return a detached deterministic frame.

        :param kwargs: Production yfinance download keyword arguments.
        :return: Copy of the configured provider frame.
        """
        calls.append(dict(kwargs))
        return batch.copy()

    monkeypatch.setattr(
        home_market_service,
        "yf",
        SimpleNamespace(download=fake_download),
    )
    monkeypatch.setattr(
        home_market_service,
        "_build_prediction_summary",
        available_prediction,
    )


def test_snapshot_uses_exact_allowlist_and_real_calculations(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One provider batch produces dynamic price, chart, and indicator fields.

    :param app: Isolated Flask application providing cache configuration.
    :param monkeypatch: Pytest helper replacing all provider/worker access.
    :return: Nothing. Assertions cover allowlisting and calculated output.
    """
    batch = build_provider_batch()
    calls: list[dict[str, object]] = []
    install_batch_provider(monkeypatch, batch, calls)

    with app.app_context():
        snapshot = home_market_service.get_home_market_snapshot()

    assert len(calls) == 1
    assert calls[0]["tickers"] == list(home_market_service.HOME_TICKERS)
    assert calls[0]["period"] == "3mo"
    assert calls[0]["interval"] == "1d"
    assert calls[0]["threads"] is False
    assert snapshot["state"] == "fresh"
    assert snapshot["provider"] == "Yahoo Finance"
    hero = snapshot["hero"]
    assert hero["price"] == pytest.approx(float(batch[("AAPL", "Close")].iloc[-1]))
    assert hero["price_display"] != "לא זמין"
    assert hero["chart_points"]
    expected_date = batch.index[-1].date()
    assert hero["as_of"] == expected_date.isoformat()
    assert hero["as_of_display"] == expected_date.strftime("%d/%m/%Y")
    assert all(metric["available"] for metric in hero["metrics"])
    assert hero["prediction"]["confidence_display"] == "61.0%"
    assert [item["ticker"] for item in snapshot["market_items"]] == [
        "^IXIC",
        "^GSPC",
        "^DJI",
        "BTC-USD",
        "^VIX",
    ]
    assert all(item["available"] for item in snapshot["market_items"])


@pytest.mark.parametrize(
    ("provider_date", "expected"),
    [
        ("2026-01-15T00:00:00-05:00", ("2026-01-15", "15/01/2026")),
        ("2026-07-15T00:00:00-04:00", ("2026-07-15", "15/07/2026")),
    ],
)
def test_daily_market_bar_preserves_winter_and_summer_trading_date(
    provider_date: str,
    expected: tuple[str, str],
) -> None:
    """Daily bars remain date-only across winter and summer provider offsets.

    :param provider_date: Daily provider index carrying a seasonal US offset.
    :param expected: ISO and user-facing trading-date strings.
    :return: Nothing. Assertions prevent fabricated Israel close times.
    """
    assert home_market_service._format_market_date(provider_date) == expected


def test_daily_market_bar_rejects_missing_date() -> None:
    """A missing daily-bar date raises a defined validation error.

    :return: Nothing. The assertion covers the negative parsing contract.
    """
    with pytest.raises(ValueError, match="trading date"):
        home_market_service._format_market_date(None)


def test_old_provider_rows_are_real_but_explicitly_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A syntactically valid old batch cannot be labeled as current market data.

    :param monkeypatch: Pytest helper isolating the prediction worker boundary.
    :return: Nothing. Assertions cover the source-age freshness policy.
    """
    fetched_at = pd.Timestamp("2026-08-24T09:00:00Z")
    batch = build_provider_batch()
    batch.index = pd.date_range(
        end=fetched_at - pd.Timedelta(days=8),
        periods=len(batch),
        freq="D",
    )
    monkeypatch.setattr(
        home_market_service,
        "_build_prediction_summary",
        available_prediction,
    )

    snapshot = home_market_service._build_snapshot(
        batch,
        fetched_at.to_pydatetime(),
    )

    assert snapshot["state"] == "stale"
    assert snapshot["notice"]
    assert snapshot["hero"]["is_stale"] is True
    assert all(item["is_stale"] for item in snapshot["market_items"])


def test_latest_missing_volume_is_unavailable_instead_of_reusing_old_value(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The last-day volume card never substitutes an older finite row.

    :param app: Isolated Flask application providing cache configuration.
    :param monkeypatch: Pytest helper replacing provider and worker access.
    :return: Nothing. Assertions cover the latest-row volume contract.
    """
    batch = build_provider_batch()
    batch.loc[batch.index[-1], ("AAPL", "Volume")] = float("nan")
    calls: list[dict[str, object]] = []
    install_batch_provider(monkeypatch, batch, calls)

    with app.app_context():
        snapshot = home_market_service.get_home_market_snapshot()

    volume = next(
        metric
        for metric in snapshot["hero"]["metrics"]
        if metric["label"] == "Volume"
    )
    assert len(calls) == 1
    assert volume["available"] is False
    assert volume["value"] is None
    assert volume["value_display"] == "לא זמין"


@pytest.mark.parametrize(
    ("age_minutes", "expected_state"),
    [(1, "fresh"), (16, "stale")],
)
def test_model_result_age_controls_fresh_or_saved_label(
    monkeypatch: pytest.MonkeyPatch,
    age_minutes: int,
    expected_state: str,
) -> None:
    """Real model scores are fresh only inside the documented age window.

    :param monkeypatch: Pytest helper replacing the worker snapshot reader.
    :param age_minutes: Age assigned to the deterministic model result.
    :param expected_state: Expected fresh/stale presentation state.
    :return: Nothing. Assertions cover current and saved-result behavior.
    """
    generated_at = pd.Timestamp.now(tz="UTC") - pd.Timedelta(minutes=age_minutes)
    worker_snapshot = {
        "generated_at": generated_at.isoformat(),
        "pairs": {
            "pair": {
                "meta_score": 0.72,
                "cutoff": 0.5,
                "display_score": 0.1,
                "buy": False,
            }
        },
    }
    worker = SimpleNamespace(symbol_snapshot=lambda symbol: worker_snapshot)
    monkeypatch.setattr(
        home_market_service,
        "get_live_prediction_service",
        lambda: worker,
    )

    prediction = home_market_service._build_prediction_summary()

    assert prediction["available"] is True
    assert prediction["state"] == expected_state
    assert prediction["is_stale"] is (expected_state == "stale")
    assert prediction["confidence_display"] == "72.0%"


def test_model_result_without_generation_time_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A score without a real generation instant is not presented as live.

    :param monkeypatch: Pytest helper replacing the worker snapshot reader.
    :return: Nothing. Assertions cover the missing-timestamp failure state.
    """
    worker_snapshot = {
        "generated_at": None,
        "pairs": {
            "pair": {
                "meta_score": 0.72,
                "cutoff": 0.5,
                "display_score": 0.1,
                "buy": False,
            }
        },
    }
    worker = SimpleNamespace(symbol_snapshot=lambda symbol: worker_snapshot)
    monkeypatch.setattr(
        home_market_service,
        "get_live_prediction_service",
        lambda: worker,
    )

    prediction = home_market_service._build_prediction_summary()

    assert prediction["available"] is False
    assert prediction["state"] == "unavailable"
    assert prediction["confidence"] is None


def test_cache_uses_valid_configured_ttl_and_refreshes_after_expiry(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A validated configured TTL prevents duplicate public provider batches.

    :param app: Isolated application whose string TTL is deliberately changed.
    :param monkeypatch: Pytest helper controlling provider and monotonic time.
    :return: Nothing. Assertions cover cache hit and post-expiry refresh.
    """
    calls: list[dict[str, object]] = []
    install_batch_provider(monkeypatch, build_provider_batch(), calls)
    clock = {"value": 100.0}

    def fake_monotonic() -> float:
        """Return the test-controlled monotonic time.

        :return: Current mutable test-clock value.
        """
        return clock["value"]

    monkeypatch.setattr(home_market_service.time, "monotonic", fake_monotonic)
    app.config["HOME_MARKET_CACHE_TTL_SECONDS"] = "10"

    with app.app_context():
        first = home_market_service.get_home_market_snapshot()
        clock["value"] = 109.0
        cached = home_market_service.get_home_market_snapshot()
        clock["value"] = 111.0
        refreshed = home_market_service.get_home_market_snapshot()

    assert len(calls) == 2
    assert first["cache_hit"] is False
    assert cached["cache_hit"] is True
    assert refreshed["cache_hit"] is False


def test_simultaneous_cache_misses_share_one_provider_batch(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Coalesce concurrent empty-cache requests into one Yahoo batch call.

    Every worker is held after observing the same initial cache miss. They are
    then released together so production locking must let one worker refresh
    while every other worker reuses that completed snapshot.

    :param app: Isolated Flask application shared through per-thread contexts.
    :param monkeypatch: Pytest helper coordinating misses and provider access.
    :return: Nothing. Assertions require one refresh and cache hits thereafter.
    """
    worker_count = 8
    batch = build_provider_batch()
    provider_calls: list[dict[str, object]] = []
    provider_calls_lock = threading.Lock()
    initial_miss_barrier = threading.Barrier(worker_count)
    worker_state = threading.local()
    original_fresh_cached_snapshot = (
        home_market_service._fresh_cached_snapshot
    )

    def coordinated_fresh_cached_snapshot(
        monotonic_now: float,
    ) -> dict[str, object] | None:
        """Hold each worker immediately after its first verified cache miss.

        :param monotonic_now: Current monotonic clock value from production.
        :return: Detached cached snapshot, or ``None`` for the initial miss.
        """
        cached = original_fresh_cached_snapshot(monotonic_now)
        if cached is None and not getattr(worker_state, "miss_observed", False):
            worker_state.miss_observed = True
            initial_miss_barrier.wait(timeout=5)
        return cached

    def fake_download(**kwargs: object) -> pd.DataFrame:
        """Capture the single permitted concurrent provider request.

        :param kwargs: Production yfinance download keyword arguments.
        :return: Copy of the deterministic provider response.
        """
        with provider_calls_lock:
            provider_calls.append(dict(kwargs))
        return batch.copy()

    def request_snapshot() -> dict[str, object]:
        """Request one snapshot inside a context local to this worker thread.

        :return: Freshly built or coalesced cached homepage market snapshot.
        """
        with app.app_context():
            return home_market_service.get_home_market_snapshot()

    monkeypatch.setattr(
        home_market_service,
        "_fresh_cached_snapshot",
        coordinated_fresh_cached_snapshot,
    )
    monkeypatch.setattr(
        home_market_service,
        "yf",
        SimpleNamespace(download=fake_download),
    )
    monkeypatch.setattr(
        home_market_service,
        "_build_prediction_summary",
        available_prediction,
    )

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = [
            executor.submit(request_snapshot) for _ in range(worker_count)
        ]
        snapshots = [future.result(timeout=10) for future in futures]

    assert len(provider_calls) == 1
    assert provider_calls[0]["tickers"] == list(
        home_market_service.HOME_TICKERS
    )
    assert sum(snapshot["cache_hit"] is False for snapshot in snapshots) == 1
    assert sum(snapshot["cache_hit"] is True for snapshot in snapshots) == (
        worker_count - 1
    )
    assert {snapshot["state"] for snapshot in snapshots} == {"fresh"}
    assert len({snapshot["hero"]["price"] for snapshot in snapshots}) == 1


@pytest.mark.parametrize(
    "configured_value",
    [True, object(), "", "0", "86401", "1.5", "not-seconds"],
    ids=[
        "boolean",
        "object",
        "empty",
        "zero",
        "above-maximum",
        "fraction",
        "non-numeric",
    ],
)
def test_invalid_cache_ttl_safely_uses_documented_default(
    app: Flask,
    configured_value: object,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Malformed TTL configuration never crashes or disables cache protection.

    :param app: Isolated application receiving one invalid configuration value.
    :param configured_value: Non-positive, out-of-range, or wrong-type TTL.
    :param caplog: Pytest log capture used to require an operational warning.
    :return: Nothing. Assertions require the 300-second fallback and warning.
    """
    app.config["HOME_MARKET_CACHE_TTL_SECONDS"] = configured_value

    with app.app_context():
        parsed = home_market_service._configured_cache_ttl_seconds()

    assert parsed == home_market_service.HOME_MARKET_CACHE_TTL_SECONDS
    assert "Invalid HOME_MARKET_CACHE_TTL_SECONDS" in caplog.text


def test_provider_failure_returns_bounded_stale_then_unavailable_data(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An outage keeps only bounded real cache data and never inserts numbers.

    :param app: Isolated application with a one-second cache TTL.
    :param monkeypatch: Pytest helper controlling provider and monotonic time.
    :return: Nothing. Assertions cover stale and expired-unavailable contracts.
    """
    batch = build_provider_batch()
    calls = {"count": 0}
    clock = {"value": 0.0}

    def sometimes_download(**kwargs: object) -> pd.DataFrame:
        """Return one successful batch, then simulate provider outages.

        :param kwargs: Ignored production download arguments.
        :return: Initial provider frame.
        :raises RuntimeError: On every refresh after the initial success.
        """
        calls["count"] += 1
        if calls["count"] > 1:
            raise RuntimeError("provider unavailable")
        return batch.copy()

    def fake_monotonic() -> float:
        """Return the controlled outage-test time.

        :return: Current mutable test-clock value.
        """
        return clock["value"]

    monkeypatch.setattr(
        home_market_service,
        "yf",
        SimpleNamespace(download=sometimes_download),
    )
    monkeypatch.setattr(
        home_market_service,
        "_build_prediction_summary",
        available_prediction,
    )
    monkeypatch.setattr(home_market_service.time, "monotonic", fake_monotonic)
    app.config["HOME_MARKET_CACHE_TTL_SECONDS"] = 1

    with app.app_context():
        fresh = home_market_service.get_home_market_snapshot()
        clock["value"] = 2.0
        stale = home_market_service.get_home_market_snapshot()
        clock["value"] = home_market_service.HOME_MARKET_MAX_STALE_SECONDS + 2.0
        unavailable = home_market_service.get_home_market_snapshot()

    assert fresh["state"] == "fresh"
    assert stale["state"] == "stale"
    assert stale["hero"]["price"] == fresh["hero"]["price"]
    assert stale["hero"]["is_stale"] is True
    assert unavailable["state"] == "unavailable"
    assert unavailable["hero"]["price"] is None
    assert all(item["value"] is None for item in unavailable["market_items"])
    assert calls["count"] == 3


def test_partial_and_malformed_provider_rows_have_explicit_unavailable_cards(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing or non-numeric provider rows do not receive fallback values.

    :param app: Isolated Flask application providing service context.
    :param monkeypatch: Pytest helper installing a partially malformed batch.
    :return: Nothing. Assertions cover per-card and top-level partial states.
    """
    batch = build_provider_batch(
        omitted_tickers={"^VIX"},
        invalid_close_tickers={"BTC-USD"},
    )
    calls: list[dict[str, object]] = []
    install_batch_provider(monkeypatch, batch, calls)

    with app.app_context():
        snapshot = home_market_service.get_home_market_snapshot()

    assert snapshot["state"] == "partial"
    cards = {item["ticker"]: item for item in snapshot["market_items"]}
    assert cards["^VIX"]["available"] is False
    assert cards["^VIX"]["value"] is None
    assert cards["BTC-USD"]["available"] is False
    assert cards["BTC-USD"]["value_display"] == "לא זמין"
    assert cards["^IXIC"]["available"] is True


def test_field_first_provider_layout_preserves_real_negative_change(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Field-first yfinance output and falling closes remain data-derived.

    :param app: Isolated Flask application providing service context.
    :param monkeypatch: Pytest helper installing alternate provider layout.
    :return: Nothing. Assertions cover robust extraction and negative styling.
    """
    batch = build_provider_batch()
    batch[("^VIX", "Close")] = list(
        reversed(batch[("^VIX", "Close")].tolist())
    )
    field_first_batch = batch.swaplevel(0, 1, axis=1)
    calls: list[dict[str, object]] = []
    install_batch_provider(monkeypatch, field_first_batch, calls)

    with app.app_context():
        snapshot = home_market_service.get_home_market_snapshot()

    vix = next(
        item for item in snapshot["market_items"] if item["ticker"] == "^VIX"
    )
    assert snapshot["state"] == "fresh"
    assert vix["change"] < 0
    assert vix["change_pct"] < 0
    assert vix["change_class"] == "negative"
    assert vix["change_display"].startswith("-")


def test_home_template_renders_dynamic_values_and_contains_no_old_mock_data(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The route renders supplied real context instead of former static values.

    :param app: Isolated application with homepage market data enabled.
    :param client: Flask client requesting the public home route.
    :param monkeypatch: Pytest helper replacing the service, not the network.
    :return: Nothing. Assertions cover dynamic HTML and removed mock content.
    """
    batch = build_provider_batch()
    monkeypatch.setattr(
        home_market_service,
        "_build_prediction_summary",
        available_prediction,
    )
    snapshot = home_market_service._build_snapshot(
        batch,
        pd.Timestamp.now(tz="UTC").to_pydatetime(),
    )

    def fake_snapshot() -> dict[str, object]:
        """Return a detached deterministic route context.

        :return: Copy-safe snapshot built entirely from test provider rows.
        """
        return snapshot

    monkeypatch.setattr(
        views.home_market_service,
        "get_home_market_snapshot",
        fake_snapshot,
    )
    app.config["HOME_MARKET_DATA_ENABLED"] = True

    response = client.get("/")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert snapshot["hero"]["price_display"] in html
    assert "61.0%" in html
    assert "Yahoo Finance" in html
    assert "שעון ישראל" in html
    assert "Fear &amp; Greed" not in html
    assert "175.43" not in html
    assert "17,689.66" not in html
    assert "67,842" not in html
    assert "סטטי" not in html


def test_disabled_home_market_mode_never_calls_provider_service(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Offline/test mode renders unavailable HTML without any provider attempt.

    :param app: Isolated test application whose market-data mode is disabled.
    :param client: Flask client requesting the public route.
    :param monkeypatch: Pytest helper that fails on accidental service access.
    :return: Nothing. Assertions require HTTP 200 and no mock numeric values.
    """

    def unexpected_snapshot() -> dict[str, object]:
        """Fail if disabled mode attempts a provider-backed snapshot.

        :return: This helper never returns successfully.
        :raises AssertionError: Always, because provider access is forbidden.
        """
        raise AssertionError("disabled homepage market data must not refresh")

    monkeypatch.setattr(
        views.home_market_service,
        "get_home_market_snapshot",
        unexpected_snapshot,
    )
    app.config["HOME_MARKET_DATA_ENABLED"] = False

    response = client.get("/")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "נתוני השוק אינם זמינים כרגע" in html
    assert "175.43" not in html
    assert "17,689.66" not in html


def test_home_market_layout_has_five_card_and_mobile_rules() -> None:
    """Protect five real cards and graceful responsive unavailable rendering.

    :return: Nothing. Source assertions cover desktop and mobile CSS contracts.
    """
    css = STYLE_PATH.read_text(encoding="utf-8")
    template = HOME_TEMPLATE_PATH.read_text(encoding="utf-8")

    assert "grid-template-columns: repeat(5, minmax(126px, 1fr));" in css
    assert ".market-chart-unavailable" in css
    assert ".market-card.unavailable" in css
    assert "@media (max-width: 860px)" in css
    assert "@media (max-width: 560px)" in css
    assert "{% for item in market.market_items %}" in template
    assert "Fear &amp; Greed" not in template
