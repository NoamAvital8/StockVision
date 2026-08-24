from __future__ import annotations

import math
from types import SimpleNamespace

import pandas as pd
import pytest

from website.services import stock_service as svc


def test_model_results_derive_buy_and_comparable_score_from_model_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Correct contradictory stored flags in stock-detail presentation rows.

    :param monkeypatch: Pytest helper supplying a deterministic worker snapshot.
    :return: Nothing. BUY and WAIT are derived from score/cutoff, and their
        user-facing scores fall on the correct sides of the common 50% boundary.
    """
    snapshot = {
        "candle_time": "2026-08-24T12:00:00+00:00",
        "generated_at": "2026-08-24T12:01:00+00:00",
        "pairs": {
            "tp_0p75_sl_0p35": {
                "name": "tp_0p75_sl_0p35",
                "meta_score": 0.90,
                "cutoff": 0.89,
                "buy": False,
            },
            "tp_1_sl_0p5": {
                "name": "tp_1_sl_0p5",
                "meta_score": 0.92,
                "cutoff": 0.93,
                "buy": True,
            },
        },
    }
    worker = SimpleNamespace(symbol_snapshot=lambda symbol: snapshot)
    monkeypatch.setattr(svc, "get_live_prediction_service", lambda: worker)

    results = svc.build_model_results("AAPL", {})
    by_name = {result["name"]: result for result in results}

    buy_result = by_name["tp_0p75_sl_0p35"]
    wait_result = by_name["tp_1_sl_0p5"]
    assert buy_result["signal"] == "BUY"
    assert buy_result["score"] >= 0.5
    assert wait_result["signal"] == "WAIT"
    assert wait_result["score"] < 0.5
    assert buy_result["score"] > wait_result["score"]


# --- normalization / validation -------------------------------------------------

def test_normalize_symbol_strips_and_uppercases():
    assert svc.normalize_symbol("  aapl ") == "AAPL"


def test_normalize_symbol_drops_invalid_characters():
    assert svc.normalize_symbol("aa$pl!") == "AAPL"


def test_normalize_range_accepts_known_value():
    assert svc.normalize_range("1mo") == "1mo"


def test_normalize_range_falls_back_to_default_for_unknown_value():
    assert svc.normalize_range("bogus") == svc.DEFAULT_RANGE


def test_normalize_interval_accepts_known_value():
    assert svc.normalize_interval("5m") == "5m"


def test_normalize_interval_falls_back_to_daily_for_unknown_value():
    assert svc.normalize_interval("bogus") == "1d"


@pytest.mark.parametrize(
    "period,expected",
    [("1d", "5m"), ("5d", "5m"), ("5y", "1wk"), ("max", "1wk"), ("1mo", "1d"), ("1y", "1d")],
)
def test_get_default_interval(period, expected):
    assert svc.get_default_interval(period) == expected


# --- safe_float / feature helpers -----------------------------------------------

def test_safe_float_parses_numeric_strings():
    assert svc.safe_float("3.14") == 3.14


def test_safe_float_rejects_non_numeric_strings():
    assert svc.safe_float("abc") is None


def test_safe_float_rejects_nan_and_infinite():
    assert svc.safe_float(float("nan")) is None
    assert svc.safe_float(float("inf")) is None


def test_safe_float_rejects_none():
    assert svc.safe_float(None) is None


def test_feature_float_returns_fallback_when_key_missing():
    assert svc.feature_float({}, "rsi", fallback=42) == 42


def test_feature_float_parses_present_key():
    assert svc.feature_float({"rsi": "70.5"}, "rsi") == 70.5


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, False),
        (0, False),
        (1, True),
        (-1, False),
        ("true", True),
        ("yes", True),
        ("1", True),
        ("false", False),
        ("no", False),
        ("", False),
        ("[0,1,0]", True),
        ("[0,0,0]", False),
    ],
)
def test_feature_truthy(value, expected):
    assert svc.feature_truthy(value) is expected


def test_parse_one_hot_value_parses_json_list_string():
    assert svc.parse_one_hot_value("[1, 0, 0]") == [1, 0, 0]


def test_parse_one_hot_value_returns_list_unchanged():
    assert svc.parse_one_hot_value([1, 2]) == [1, 2]


def test_parse_one_hot_value_returns_empty_list_for_non_list_string():
    assert svc.parse_one_hot_value("not-a-list") == []


@pytest.mark.parametrize(
    "value,expected",
    [
        ("[1,0,0]", "Detected"),
        ("[0,1,0]", "Waiting for Breakout"),
        ("[0,0,1]", "Not Detected"),
        (None, "Not Detected"),
        (1, "Detected"),
        (0, "Not Detected"),
    ],
)
def test_decode_double_bottom_status(value, expected):
    assert svc.decode_double_bottom_status(value) == expected


def test_detected_status():
    assert svc.detected_status(1) == "Detected"
    assert svc.detected_status(0) == "Not Detected"


# --- formatting -------------------------------------------------------------

def test_format_price_formats_currency():
    assert svc.format_price(1234.5) == "$1,234.50"


def test_format_price_handles_missing_value():
    assert svc.format_price(None) == "לא זמין"


def test_format_number_formats_without_currency_symbol():
    assert svc.format_number(1234.5) == "1,234.50"


def test_format_change_formats_positive_change():
    assert svc.format_change(1.5, 2.3) == "+1.50 (+2.30%)"


def test_format_change_formats_negative_change():
    assert svc.format_change(-1.5, -2.3) == "-1.50 (-2.30%)"


def test_format_change_handles_missing_values():
    assert svc.format_change(None, None) == "לא זמין"


@pytest.mark.parametrize(
    "value,expected",
    [(5.5, "+5.50%"), (-5.5, "-5.50%"), (None, "לא זמין")],
)
def test_format_signed_percent(value, expected):
    assert svc.format_signed_percent(value) == expected


@pytest.mark.parametrize(
    "value,expected",
    [
        (500, "500"),
        (1_500, "1.50K"),
        (2_500_000, "2.50M"),
        (3_200_000_000, "3.20B"),
        (None, "לא זמין"),
    ],
)
def test_format_compact_number(value, expected):
    assert svc.format_compact_number(value) == expected


def test_format_datetime_drops_midnight_time_component():
    assert svc.format_datetime("2024-01-01T00:00:00") == "2024-01-01"


def test_format_datetime_keeps_time_when_not_midnight():
    """Convert a naive UTC timestamp with the winter Israel UTC+2 offset.

    :return: Nothing. The fixed input must render in Israel standard time.
    """
    assert svc.format_datetime("2024-01-01T13:45:00") == "2024-01-01 15:45"


def test_format_datetime_uses_summer_israel_offset():
    """Convert a naive UTC market timestamp with the summer UTC+3 offset.

    :return: Nothing. The fixed input must render in Israel daylight time.
    """
    assert svc.format_datetime("2024-08-01T13:45:00") == "2024-08-01 16:45"


def test_format_datetime_returns_none_for_empty_input():
    assert svc.format_datetime(None) is None
    assert svc.format_datetime("") is None


def test_candlestick_chart_uses_israel_time_for_axis_and_hover_labels(
    monkeypatch: pytest.MonkeyPatch,
):
    """Convert chart x-axis and hover timestamps to Israel daylight time.

    :param monkeypatch: Pytest helper capturing the Plotly figure without
        serializing its multi-megabyte JavaScript bundle.
    :return: Nothing. The rendered Plotly payload contains the local wall time
        and UTC+3 offset for one deterministic summer candle.
    """
    captured: dict[str, object] = {}

    def capture_chart(figure: object, **options: object) -> str:
        """Capture one Plotly figure and its post-script options.

        :param figure: Configured Plotly figure under test.
        :param options: Serialization flags and generated post script.
        :return: Small deterministic replacement for serialized chart HTML.
        """
        captured.update(figure=figure, options=options)
        return "<div>captured chart</div>"

    monkeypatch.setattr(svc, "to_html", capture_chart)

    html = svc.build_candlestick_chart(
        "AAPL",
        [
            {
                "date": "2026-08-24T12:00:00+00:00",
                "open": 100.0,
                "high": 102.0,
                "low": 99.0,
                "close": 101.0,
                "volume": 1_000,
            }
        ],
    )

    assert html == "<div>captured chart</div>"
    figure = captured["figure"]
    assert list(figure.data[0].x) == ["2026-08-24T15:00:00+0300"]
    assert list(figure.data[0].customdata) == ["Aug 24, 2026 15:00"]
    post_script = captured["options"]["post_script"]
    assert "2026-08-24T15:00:00+0300" in post_script
    assert "Asia/Jerusalem" in post_script


def test_describe_source_maps_known_sources():
    assert svc.describe_source({"source": "local"}) == "stockdata"
    assert svc.describe_source({"source": "yfinance_cache"}) == "Yahoo Finance cache"
    assert svc.describe_source({"source": "yfinance"}) == "Yahoo Finance"
    assert svc.describe_source({"source": "none"}) == "לא זמין"


# --- CSS class thresholds ----------------------------------------------------

def test_indicator_class():
    assert svc.indicator_class(5) == "positive"
    assert svc.indicator_class(-5) == "negative"
    assert svc.indicator_class(None) == "muted"


def test_class_for_rsi_flags_overbought_and_oversold():
    assert svc.class_for_rsi(80) == "negative"
    assert svc.class_for_rsi(20) == "positive"
    assert svc.class_for_rsi(50) == "technical-value"
    assert svc.class_for_rsi(None) == "muted"


def test_class_for_cci_flags_extremes():
    assert svc.class_for_cci(150) == "negative"
    assert svc.class_for_cci(-150) == "positive"
    assert svc.class_for_cci(0) == "technical-value"
    assert svc.class_for_cci(None) == "muted"


# --- candle list <-> DataFrame conversions -----------------------------------

CANDLES = [
    {"date": "2024-01-01T00:00:00", "open": 10, "high": 12, "low": 9, "close": 11, "volume": 1000},
    {"date": "2024-01-02T00:00:00", "open": 11, "high": 13, "low": 10, "close": 12, "volume": 1500},
]


def test_candles_to_frame_round_trips_through_frame_to_candles():
    frame = svc.candles_to_frame(CANDLES)
    restored = svc.frame_to_candles(frame)
    assert [c["close"] for c in restored] == [11.0, 12.0]
    assert [c["volume"] for c in restored] == [1000, 1500]


def test_candles_to_frame_drops_rows_with_invalid_price_data():
    broken = CANDLES + [{"date": "2024-01-03T00:00:00", "open": None, "high": 1, "low": 1, "close": 1, "volume": 1}]
    frame = svc.candles_to_frame(broken)
    assert len(frame) == 2


def test_filter_candles_by_range_max_returns_all_candles():
    assert svc.filter_candles_by_range(CANDLES, "max") == CANDLES


def test_filter_candles_by_range_drops_candles_outside_window():
    candles = [
        {"date": "2024-01-01T00:00:00", "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1},
        {"date": "2024-06-01T00:00:00", "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1},
    ]
    filtered = svc.filter_candles_by_range(candles, "1mo")
    assert len(filtered) == 1
    assert filtered[0]["date"].startswith("2024-06-01")


def test_history_frame_to_candles_converts_yfinance_style_frame():
    frame = pd.DataFrame(
        {
            "Open": [10.0],
            "High": [12.0],
            "Low": [9.0],
            "Close": [11.0],
            "Volume": [1000],
        },
        index=pd.DatetimeIndex(["2024-01-01"], name="Date"),
    )
    candles = svc.history_frame_to_candles(frame)
    assert len(candles) == 1
    assert candles[0]["close"] == 11.0
    assert candles[0]["volume"] == 1000


def test_history_frame_to_candles_returns_empty_list_for_empty_frame():
    assert svc.history_frame_to_candles(pd.DataFrame()) == []


# --- summarize_latest_price ---------------------------------------------------

def test_summarize_latest_price_with_no_candles_returns_placeholder_values():
    summary = svc.summarize_latest_price([])
    assert summary["last"] is None
    assert summary["display"] == "לא זמין"


def test_summarize_latest_price_computes_change_between_last_two_candles():
    candles = [
        {"date": "2024-01-01T00:00:00", "close": 100, "volume": 10},
        {"date": "2024-01-02T00:00:00", "close": 110, "volume": 20},
    ]
    summary = svc.summarize_latest_price(candles)
    assert summary["last"] == 110
    assert summary["previous"] == 100
    assert summary["change"] == 10
    assert summary["change_pct"] == pytest.approx(10.0)
    assert summary["change_class"] == "positive"


def test_summarize_latest_price_marks_negative_change():
    candles = [
        {"date": "2024-01-01T00:00:00", "close": 110, "volume": 10},
        {"date": "2024-01-02T00:00:00", "close": 100, "volume": 20},
    ]
    summary = svc.summarize_latest_price(candles)
    assert summary["change"] == -10
    assert summary["change_class"] == "negative"


# --- indicator math -----------------------------------------------------------

def test_calculate_rsi_returns_none_when_series_shorter_than_window():
    close = pd.Series([float(i) for i in range(10)])
    assert svc.calculate_rsi(close, window=14) is None


def test_calculate_rsi_returns_none_for_strictly_increasing_series():
    # loss is 0 for every step in the window, so the implementation's
    # gain/loss ratio divides by NaN (0 replaced with NaN) instead of
    # yielding the textbook RSI=100 for a pure uptrend.
    close = pd.Series([float(i) for i in range(1, 21)])
    assert svc.calculate_rsi(close, window=14) is None


def test_calculate_rsi_is_bounded_for_a_mixed_series():
    close = pd.Series([10, 11, 10, 12, 11, 13, 12, 14, 13, 15, 14, 16, 15, 17, 16, 18], dtype=float)
    rsi = svc.calculate_rsi(close, window=14)
    assert rsi is not None
    assert 0 <= rsi <= 100


def test_calculate_cci_returns_none_when_series_shorter_than_window():
    series = pd.Series([float(i) for i in range(5)])
    assert svc.calculate_cci(series, series, series, window=20) is None


def test_calculate_cci_returns_none_for_flat_series():
    # zero mean-deviation is replaced with NaN before dividing, same
    # caveat as RSI above.
    flat = pd.Series([100.0] * 25)
    assert svc.calculate_cci(flat, flat, flat, window=20) is None


def test_calculate_atr_pct_returns_none_when_series_shorter_than_window():
    series = pd.Series([float(i) for i in range(5)])
    assert svc.calculate_atr_pct(series, series, series, window=14) is None


def test_calculate_atr_pct_is_zero_for_flat_series():
    flat = pd.Series([100.0] * 20)
    assert svc.calculate_atr_pct(flat, flat, flat, window=14) == 0.0


# --- fibonacci / indicator card builders --------------------------------------

def test_build_fibonacci_signal_matches_first_true_feature():
    features = {"In Golden Zone": True}
    signal = svc.build_fibonacci_signal(features)
    assert signal["value"] == "In Golden Zone"


def test_build_fibonacci_signal_defaults_to_not_detected():
    signal = svc.build_fibonacci_signal({})
    assert signal["value"] == "Not Detected"


def test_indicator_card_uses_formatter_and_class():
    card = svc.indicator_card("RSI 14", 80, css_class=svc.class_for_rsi(80))
    assert card["label"] == "RSI 14"
    assert card["class"] == "negative"


def test_indicator_card_handles_missing_value():
    card = svc.indicator_card("RSI 14", None)
    assert card["value"] == "לא זמין"


def test_status_indicator_card_shape():
    card = svc.status_indicator_card("Golden Cross", "Detected")
    assert card == {"label": "Golden Cross", "value": "Detected", "class": "strategy-status"}
