from __future__ import annotations

import importlib
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = PROJECT_ROOT / "stockvision_landing" / "web"
sys.path.insert(0, str(WEB_ROOT))

from website import create_app, db
from website.models import ManagedSymbol
from website.services.live_prediction_service import LivePredictionService
from website.services.live_prediction_service import calibrated_display_score
from website.services.live_prediction_service import next_scheduled_run
from website.services.live_prediction_service import signal_display_score


NEW_YORK = ZoneInfo("America/New_York")


def test_live_pipeline_imports_all_runtime_dependencies() -> None:
    """Import the complete live pipeline without network or model execution.

    Args:
        None.

    Returns:
        None. The assertions verify that required runtime dependencies are
        installed and the pipeline exposes its core inference objects.
    """
    pipeline = importlib.import_module("live_intraday_pipeline")

    assert pipeline.PairDefinition is not None
    assert pipeline.ModelBundle is not None


def test_next_five_minute_run_uses_exact_boundary():
    after = datetime(2026, 7, 24, 12, 12, tzinfo=NEW_YORK)

    scheduled = next_scheduled_run(after)

    assert scheduled == datetime(2026, 7, 24, 12, 15, 0, tzinfo=NEW_YORK)


def test_schedule_skips_closed_market_and_uses_first_completed_candle():
    after = datetime(2026, 7, 24, 16, 0, 10, tzinfo=NEW_YORK)

    scheduled = next_scheduled_run(after)

    assert scheduled == datetime(2026, 7, 27, 9, 35, 0, tzinfo=NEW_YORK)


def test_schedule_respects_early_close_and_exchange_holiday():
    before_early_close = datetime(2026, 12, 24, 12, 59, tzinfo=NEW_YORK)
    after_early_close = datetime(2026, 12, 24, 13, 0, 1, tzinfo=NEW_YORK)

    final_candle = next_scheduled_run(before_early_close)
    next_session = next_scheduled_run(after_early_close)

    assert final_candle == datetime(2026, 12, 24, 13, 0, 0, tzinfo=NEW_YORK)
    assert next_session == datetime(2026, 12, 28, 9, 35, 0, tzinfo=NEW_YORK)


def test_completed_frame_filter_rejects_current_five_minute_candle(tmp_path):
    service = LivePredictionService(
        project_root=PROJECT_ROOT,
        state_path=tmp_path / "predictions.json",
    )
    index = pd.DatetimeIndex(["2026-07-24 14:20:00", "2026-07-24 14:25:00"])
    frame = pd.DataFrame({"Close": [100.0, 101.0]}, index=index)

    completed = service._completed_frames(
        {"AAPL": frame},
        datetime(2026, 7, 24, 14, 29, 59, tzinfo=timezone.utc),
    )

    assert completed["AAPL"].index.tolist() == [pd.Timestamp("2026-07-24 14:20:00")]


def test_prediction_summary_marks_symbol_buy_when_either_pair_is_buy(tmp_path):
    service = LivePredictionService(
        project_root=PROJECT_ROOT,
        state_path=tmp_path / "predictions.json",
    )
    service._predictions = {
        "AAPL": {
            "pairs": {
                "tp_0p75_sl_0p35": {
                    "buy": False,
                    "meta_score": 0.41,
                    "cutoff": 0.8919040043152322,
                },
                "tp_1_sl_0p5": {
                    # The stale stored flag is deliberately wrong. BUY must be
                    # derived from score >= cutoff, never trusted from JSON.
                    "buy": False,
                    "meta_score": 0.95,
                    "cutoff": 0.9291926274656919,
                },
            }
        },
        "MSFT": {
            "pairs": {
                "tp_0p75_sl_0p35": {
                    "buy": False,
                    "meta_score": 0.65,
                    "cutoff": 0.8919040043152322,
                },
                "tp_1_sl_0p5": {
                    "buy": False,
                    "meta_score": 0.55,
                    "cutoff": 0.9291926274656919,
                },
            }
        },
    }

    summary = service.prediction_summary_snapshot()

    assert summary["buy_symbols"] == ["AAPL"]
    assert summary["meta_scores"] == {"AAPL": 0.95, "MSFT": 0.65}
    assert summary["display_scores"]["AAPL"] == pytest.approx(
        signal_display_score(0.95, 0.9291926274656919)
    )
    assert summary["display_scores"]["MSFT"] == pytest.approx(
        signal_display_score(0.65, 0.8919040043152322)
    )
    assert summary["display_scores"]["AAPL"] >= 0.5
    assert summary["display_scores"]["MSFT"] < 0.5


def test_buy_signal_ranks_above_higher_raw_wait_score(tmp_path):
    """Normalize unlike strategy cutoffs before stock-level comparison.

    :param tmp_path: Isolated prediction-state path.
    :return: Nothing. A valid BUY must rank above a numerically higher raw WAIT
        score, reproducing and preventing the reported cross-strategy bug.
    """
    service = LivePredictionService(
        project_root=PROJECT_ROOT,
        state_path=tmp_path / "predictions.json",
    )
    service._predictions = {
        "BUY1": {
            "pairs": {
                "tp_0p75_sl_0p35": {
                    "meta_score": 0.90,
                    "cutoff": 0.89,
                    "buy": False,
                }
            }
        },
        "WAIT1": {
            "pairs": {
                "tp_1_sl_0p5": {
                    "meta_score": 0.92,
                    "cutoff": 0.93,
                    "buy": True,
                }
            }
        },
    }

    summary = service.prediction_summary_snapshot()

    assert summary["meta_scores"]["WAIT1"] > summary["meta_scores"]["BUY1"]
    assert summary["buy_symbols"] == ["BUY1"]
    assert summary["display_scores"]["BUY1"] >= 0.5
    assert summary["display_scores"]["WAIT1"] < 0.5
    assert summary["display_scores"]["BUY1"] > summary["display_scores"]["WAIT1"]


def test_display_score_maps_each_cutoff_to_its_measured_precision():
    assert calibrated_display_score(
        0.8919040043152322,
        0.8919040043152322,
        0.4365079365079365,
    ) == pytest.approx(0.4365079365079365)
    assert calibrated_display_score(
        0.9291926274656919,
        0.9291926274656919,
        0.5,
    ) == pytest.approx(0.5)


def test_live_schedule_defaults_are_fixed_in_code(monkeypatch, tmp_path):
    monkeypatch.setenv("LIVE_PREDICTION_INTERVAL_MINUTES", "30")
    monkeypatch.setenv("LIVE_PREDICTION_SECOND", "45")

    service = LivePredictionService(
        project_root=PROJECT_ROOT,
        state_path=tmp_path / "predictions.json",
    )

    assert service.interval_minutes == 5
    assert service.schedule_second == 0


def test_prediction_worker_symbol_source_reads_catalog_changes(monkeypatch):
    """Expose post-startup administrator approvals to the prediction worker.

    :param monkeypatch: Pytest environment isolation helper.
    :return: Nothing. A symbol activated after app creation appears in a fresh
        source read without recreating the application or prediction service.
    """
    monkeypatch.setenv("STOCKVISION_SERVICE_ROLE", "prediction")
    app = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
        }
    )
    service = app.extensions["live_prediction_service"]
    assert service.symbol_source is not None

    before = service.symbol_source()
    dynamic_symbol = "ZZZZ"
    with app.app_context():
        db.session.add(ManagedSymbol(symbol=dynamic_symbol, is_active=True))
        db.session.commit()

    after = service.symbol_source()

    assert dynamic_symbol not in before
    assert dynamic_symbol in after


def test_prediction_status_routes_and_meta_score_ordering_work_while_disabled(monkeypatch):
    app = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
        }
    )
    service = app.extensions["live_prediction_service"]
    monkeypatch.setattr(
        service,
        "_predictions",
        {
            "AAPL": {
                "pairs": {
                    "tp_0p75_sl_0p35": {
                        "buy": False,
                        "meta_score": 0.10,
                        "cutoff": 0.8919040043152322,
                    },
                    "tp_1_sl_0p5": {
                        "buy": False,
                        "meta_score": 0.80,
                        "cutoff": 0.9291926274656919,
                    },
                }
            },
            "TSLA": {
                "pairs": {
                    "tp_0p75_sl_0p35": {
                        "buy": True,
                        "meta_score": 0.90,
                        "cutoff": 0.8919040043152322,
                    }
                }
            },
        },
    )

    with app.test_client() as client:
        status = client.get("/status")
        prediction = client.get("/api/predictions/AAPL")
        summary = client.get("/api/predictions/summary")
        stock_page = client.get("/stocks/AAPL")
        stocks_page = client.get("/stocks")

    assert status.status_code == 200
    assert "live_predictions" in status.get_json()
    assert prediction.status_code == 200
    assert prediction.get_json()["symbol"] == "AAPL"
    assert summary.status_code == 200
    assert "buy_symbols" in summary.get_json()
    assert summary.get_json()["meta_scores"] == {"AAPL": 0.80, "TSLA": 0.90}
    assert set(summary.get_json()["display_scores"]) == {"AAPL", "TSLA"}
    assert stock_page.status_code == 200
    assert (
        b'<option value="1" data-pair-option="tp_1_sl_0p5" selected>'
        in stock_page.data
    )
    assert b'class="model-result-card active"' in stock_page.data
    assert b'data-model-result-card="1"' in stock_page.data
    assert stocks_page.status_code == 200
    assert b"data-stocks-live-page" in stocks_page.data
    assert b"data-stocks-predicting" in stocks_page.data
    assert b"score:" in stocks_page.data
    assert b"Signal Score" in stock_page.data
    assert b'class="symbol-card symbol-card-buy"' in stocks_page.data
    assert stocks_page.data.index(b'data-stock-symbol="TSLA"') < stocks_page.data.index(
        b'data-stock-symbol="AAPL"'
    )


@pytest.mark.skipif(
    os.environ.get("RUN_LIVE_PREDICTION_TEST") != "1",
    reason="requires live Yahoo Finance access and the saved model artifacts",
)
def test_two_symbol_live_prediction_cycle(monkeypatch, tmp_path):
    monkeypatch.setenv("LIVE_PREDICTION_SYMBOLS", "AAPL MSFT")
    service = LivePredictionService(
        project_root=PROJECT_ROOT,
        state_path=tmp_path / "live_predictions.json",
    )

    service._initialize()
    produced_predictions = service.run_prediction_cycle(use_startup_fallback=True)
    payload = service.all_predictions_snapshot()

    assert produced_predictions
    assert set(payload["predictions"]) == {"AAPL", "MSFT"}
    assert payload["status"]["symbols_predicted"] == 2
    assert payload["status"]["nonfinite_fills"] == 0
    for prediction in payload["predictions"].values():
        assert set(prediction["pairs"]) == {
            "tp_0p75_sl_0p35",
            "tp_1_sl_0p5",
        }
