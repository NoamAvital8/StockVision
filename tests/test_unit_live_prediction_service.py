from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timezone

import pytest

from website.services import live_prediction_service as svc


# --- calibrated_display_score --------------------------------------------------

def test_calibrated_display_score_scales_by_precision_over_cutoff():
    # meta_score == cutoff, so the result collapses to precision_at_cutoff.
    assert svc.calibrated_display_score(0.6, 0.6, 0.437) == pytest.approx(0.437)


def test_calibrated_display_score_returns_none_when_any_input_missing():
    assert svc.calibrated_display_score(None, 0.6, 0.4) is None
    assert svc.calibrated_display_score(0.6, None, 0.4) is None
    assert svc.calibrated_display_score(0.6, 0.6, None) is None


def test_calibrated_display_score_returns_none_for_non_positive_cutoff():
    assert svc.calibrated_display_score(0.6, 0.0, 0.4) is None
    assert svc.calibrated_display_score(0.6, -0.1, 0.4) is None


def test_calibrated_display_score_clamps_to_unit_interval():
    assert svc.calibrated_display_score(10.0, 0.1, 0.9) == 1.0
    assert svc.calibrated_display_score(-10.0, 0.1, 0.9) == 0.0


# --- signal_display_score ------------------------------------------------------

@pytest.mark.parametrize(
    ("meta_score", "cutoff", "expected"),
    [
        (0.0, 0.8, 0.0),
        (0.4, 0.8, 0.25),
        (0.8, 0.8, 0.5),
        (0.9, 0.8, 0.75),
        (1.0, 0.8, 1.0),
        (1.0, 1.0, 0.5),
    ],
)
def test_signal_display_score_maps_every_cutoff_to_common_buy_boundary(
    meta_score,
    cutoff,
    expected,
):
    """Map valid WAIT and BUY outputs to opposite sides of 50 percent.

    :param meta_score: Deterministic model output under test.
    :param cutoff: Deterministic strategy threshold under test.
    :param expected: Expected threshold-relative score.
    :return: Nothing. The normalized score is compared exactly or closely.
    """
    assert svc.signal_display_score(meta_score, cutoff) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("meta_score", "cutoff"),
    [
        (None, 0.5),
        ("0.7", 0.5),
        (True, 0.5),
        (float("nan"), 0.5),
        (float("inf"), 0.5),
        (-0.1, 0.5),
        (1.1, 0.5),
        (0.7, 0.0),
        (0.7, 1.1),
    ],
)
def test_signal_display_score_rejects_invalid_values(meta_score, cutoff):
    """Reject malformed values before any arithmetic or BUY classification.

    :param meta_score: Invalid raw score candidate.
    :param cutoff: Invalid or accompanying cutoff candidate.
    :return: Nothing. Invalid input produces no score and never a BUY signal.
    """
    assert svc.signal_display_score(meta_score, cutoff) is None
    assert svc.prediction_is_buy(meta_score, cutoff) is False


def test_snapshot_recomputes_stale_buy_boolean_from_score_and_cutoff(tmp_path):
    """Never expose a persisted BUY Boolean that contradicts model numbers.

    :param tmp_path: Isolated state-file location for the service.
    :return: Nothing. Both positive and negative contradictions are corrected.
    """
    service = svc.LivePredictionService(
        project_root=tmp_path,
        state_path=tmp_path / "prediction.json",
    )
    service._predictions = {
        "AAPL": {
            "pairs": {
                "tp_0p75_sl_0p35": {
                    "meta_score": 0.9,
                    "cutoff": 0.8,
                    "buy": False,
                },
                "tp_1_sl_0p5": {
                    "meta_score": 0.7,
                    "cutoff": 0.8,
                    "buy": True,
                },
            }
        }
    }

    pairs = service.symbol_snapshot("AAPL")["pairs"]

    assert pairs["tp_0p75_sl_0p35"]["buy"] is True
    assert pairs["tp_0p75_sl_0p35"]["display_score"] >= 0.5
    assert pairs["tp_1_sl_0p5"]["buy"] is False
    assert pairs["tp_1_sl_0p5"]["display_score"] < 0.5


# --- _environment_bool ----------------------------------------------------------

def test_environment_bool_uses_default_when_unset(monkeypatch):
    monkeypatch.delenv("STOCKVISION_TEST_FLAG", raising=False)
    assert svc._environment_bool("STOCKVISION_TEST_FLAG", True) is True
    assert svc._environment_bool("STOCKVISION_TEST_FLAG", False) is False


@pytest.mark.parametrize("value", ["0", "false", "False", "no", "off"])
def test_environment_bool_recognizes_falsy_strings(monkeypatch, value):
    monkeypatch.setenv("STOCKVISION_TEST_FLAG", value)
    assert svc._environment_bool("STOCKVISION_TEST_FLAG", True) is False


@pytest.mark.parametrize("value", ["1", "true", "yes", "anything-else"])
def test_environment_bool_treats_other_strings_as_true(monkeypatch, value):
    monkeypatch.setenv("STOCKVISION_TEST_FLAG", value)
    assert svc._environment_bool("STOCKVISION_TEST_FLAG", False) is True


# --- next_scheduled_run validation ----------------------------------------------

def test_next_scheduled_run_rejects_interval_that_does_not_divide_an_hour():
    with pytest.raises(ValueError):
        svc.next_scheduled_run(datetime.now(timezone.utc), interval_minutes=7)


def test_next_scheduled_run_rejects_out_of_range_second():
    with pytest.raises(ValueError):
        svc.next_scheduled_run(datetime.now(timezone.utc), second=70)


# --- LivePairSpec ---------------------------------------------------------------

def test_live_pair_spec_is_immutable():
    spec = svc.LivePairSpec("test", 1.0, 0.5, 0.5)
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.tp_pct = 2.0


def test_pair_spec_by_name_matches_live_pair_specs():
    for spec in svc.LIVE_PAIR_SPECS:
        assert svc.PAIR_SPEC_BY_NAME[spec.name] is spec


def test_web_service_reloads_snapshot_written_by_external_worker(tmp_path):
    state_path = tmp_path / "live_predictions.json"
    state_path.write_text(
        json.dumps(
            {
                "created_at": "2026-08-19T10:00:00+00:00",
                "status": {"phase": "ready", "initialized": True},
                "predictions": {"AAPL": {"symbol": "AAPL", "pairs": {}}},
            }
        ),
        encoding="utf-8",
    )
    service = svc.LivePredictionService(
        project_root=tmp_path,
        state_path=state_path,
        symbols=[],
    )

    state_path.write_text(
        json.dumps(
            {
                "created_at": "2026-08-19T10:05:00+00:00",
                "status": {"phase": "ready", "initialized": True},
                "predictions": {
                    "MSFT": {
                        "symbol": "MSFT",
                        "close": 421.5,
                        "pairs": {},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    service._state_mtime_ns = None

    assert service.symbol_snapshot("AAPL") is None
    assert service.symbol_snapshot("MSFT")["close"] == pytest.approx(421.5)


def test_scheduled_cycle_rewarms_and_predicts_newly_approved_symbol(
    monkeypatch,
    tmp_path,
):
    """Include a database-approved symbol without restarting the worker.

    :param monkeypatch: Pytest patch helper for isolating model warmup/inference.
    :param tmp_path: Isolated prediction snapshot directory.
    :return: Nothing. The new symbol reaches the next cycle after one rewarm.
    """
    active_symbols = ["AAPL"]
    service = svc.LivePredictionService(
        project_root=tmp_path,
        state_path=tmp_path / "prediction.json",
        symbols=["AAPL"],
        symbol_source=lambda: active_symbols,
    )
    initialization_symbols = []
    cycle_calls = []
    monkeypatch.setattr(
        service,
        "_initialize",
        lambda: initialization_symbols.append(service.symbols),
    )

    def record_cycle(use_startup_fallback=False):
        cycle_calls.append((service.symbols, use_startup_fallback))
        return True

    monkeypatch.setattr(service, "run_prediction_cycle", record_cycle)
    active_symbols.append("nvda")

    assert service.run_scheduled_prediction_cycle() is True
    assert initialization_symbols == [["AAPL", "NVDA"]]
    assert cycle_calls == [(["AAPL", "NVDA"], True)]
    assert service.status_snapshot()["symbols_configured"] == 2

    assert service.run_scheduled_prediction_cycle() is True
    assert initialization_symbols == [["AAPL", "NVDA"]]
    assert cycle_calls[-1] == (["AAPL", "NVDA"], False)


def test_symbol_refresh_removes_deactivated_stock_prediction(tmp_path):
    """Delete stale scores as soon as a symbol leaves the managed catalog.

    :param tmp_path: Isolated prediction snapshot directory.
    :return: Nothing. Only active symbols remain in memory and persisted JSON.
    """
    service = svc.LivePredictionService(
        project_root=tmp_path,
        state_path=tmp_path / "prediction.json",
        symbols=["AAPL", "MSFT"],
        symbol_source=lambda: ["MSFT"],
    )
    service._predictions = {
        "AAPL": {"symbol": "AAPL", "pairs": {}},
        "MSFT": {"symbol": "MSFT", "pairs": {}},
    }

    assert service._refresh_active_symbols() is True
    assert service.symbols == ["MSFT"]
    assert service.symbol_snapshot("AAPL") is None
    assert set(service.all_predictions_snapshot()["predictions"]) == {"MSFT"}

    persisted = json.loads(service.state_path.read_text(encoding="utf-8"))
    assert set(persisted["predictions"]) == {"MSFT"}


def test_symbol_refresh_keeps_last_good_set_when_database_read_fails(tmp_path):
    """Keep inference available during a transient catalog database failure.

    :param tmp_path: Isolated prediction snapshot directory.
    :return: Nothing. A failed source read does not erase configured symbols.
    """
    def unavailable_source():
        raise RuntimeError("database unavailable")

    service = svc.LivePredictionService(
        project_root=tmp_path,
        state_path=tmp_path / "prediction.json",
        symbols=["AAPL"],
        symbol_source=unavailable_source,
    )

    assert service._refresh_active_symbols() is False
    assert service.symbols == ["AAPL"]
