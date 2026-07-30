from __future__ import annotations

import dataclasses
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
