from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from weigh import logger_core
from weigh.scale_backend import ScaleReading


APP_PATH = Path(__file__).resolve().parent.parent / "src" / "weigh" / "app.py"

FAKE_TIME_STATUS = {
    "has_internet": True,
    "ntp_synced": True,
    "ntp_message": "NTP synchronized",
    "time_valid": True,
    "time_warning": None,
    "needs_manual_time_set": False,
}


def _find_button(at: AppTest, *, label: str | None = None, key: str | None = None):
    for btn in at.button:
        if key is not None and btn.key == key:
            return btn
        if label is not None and btn.label == label:
            return btn
    return None


def _has_manual_dialog(at: AppTest) -> bool:
    return _find_button(at, key="save_manual") is not None


def _has_temp_dialog(at: AppTest) -> bool:
    return _find_button(at, key="save_temp") is not None


@pytest.fixture
def app_harness(temp_db, monkeypatch):
    """Run src/weigh/app.py with an isolated DB, mocked scale, and mocked time sync."""
    monkeypatch.setenv("WEIGHIT_WEIGHT_UPDATE_INTERVAL", "0")
    st.cache_resource.clear()
    st.cache_data.clear()

    fake_scale = MagicMock()
    fake_scale.get_latest.return_value = ScaleReading(0.0, "lb", True)
    fake_scale.read_stable_weight.return_value = ScaleReading(0.0, "lb", True)

    with (
        patch("weigh.scale_backend.DymoHIDScale", return_value=fake_scale),
        patch("weigh.system_time.get_time_sync_status", return_value=FAKE_TIME_STATUS),
    ):
        at = AppTest.from_file(APP_PATH, default_timeout=15)
        at.run()
        assert not at.exception
        yield at, fake_scale

    st.cache_resource.clear()
    st.cache_data.clear()


def test_dismissed_manual_dialog_does_not_reopen_on_valid_scale_reading(app_harness):
    """Dismissing the manual popup via X must not reopen it on subsequent valid scale reads."""
    at, fake_scale = app_harness

    # Trigger manual entry dialog with 0.0 lb reading
    _find_button(at, label="Produce").click().run()
    assert not at.exception
    assert _has_manual_dialog(at)
    assert at.session_state["show_manual_entry_dialog"] is False

    # User dismisses dialog via X (no Cancel/Save click), then weighs a real 5.5 lb item
    fake_scale.get_latest.return_value = ScaleReading(5.5, "lb", True)
    fake_scale.read_stable_weight.return_value = ScaleReading(5.5, "lb", True)
    _find_button(at, label="Produce").click().run()

    assert not at.exception
    assert not _has_manual_dialog(at)
    assert at.session_state["show_manual_entry_dialog"] is False
    assert at.session_state["manual_entry_type_info"] is None

    entries = logger_core.get_recent_entries(10)
    assert len(entries) == 1
    assert entries[0]["type"] == "Produce"
    assert entries[0]["weight_lb"] == pytest.approx(5.5)


def test_dismissed_manual_dialog_does_not_reopen_on_other_reruns(app_harness):
    """After dismissing via X, unrelated main-page reruns must not reopen the manual dialog."""
    at, _ = app_harness

    _find_button(at, label="Produce").click().run()
    assert _has_manual_dialog(at)

    # Trigger an unrelated full rerun without clicking Cancel or Save
    _find_button(at, key="refresh_scale").click().run()

    assert not at.exception
    assert not _has_manual_dialog(at)
    assert at.session_state["show_manual_entry_dialog"] is False


def test_valid_scale_reading_clears_stale_manual_dialog_state(app_harness):
    """on_log() clears stale manual dialog state on valid readings, including temp-tracked types."""
    at, fake_scale = app_harness

    # Simulate stale manual dialog state still present in session_state
    at.session_state["show_manual_entry_dialog"] = True
    at.session_state["manual_entry_type_info"] = {
        "name": "Produce",
        "sort_order": 0,
        "requires_temp": False,
    }
    at.session_state["manual_dialog_processed"] = False

    # Valid non-temp reading logs entry and clears stale state without opening manual dialog
    fake_scale.get_latest.return_value = ScaleReading(6.2, "lb", True)
    fake_scale.read_stable_weight.return_value = ScaleReading(6.2, "lb", True)
    _find_button(at, label="Produce").click().run()

    assert not at.exception
    assert not _has_manual_dialog(at)
    assert at.session_state["show_manual_entry_dialog"] is False
    assert at.session_state["manual_entry_type_info"] is None

    # Repeat stale state before a valid temp-tracked reading (Meat) to avoid dual-dialog error
    at.session_state["show_manual_entry_dialog"] = True
    at.session_state["manual_entry_type_info"] = {
        "name": "Produce",
        "sort_order": 0,
        "requires_temp": False,
    }
    at.session_state["manual_dialog_processed"] = False

    fake_scale.get_latest.return_value = ScaleReading(4.2, "lb", True)
    fake_scale.read_stable_weight.return_value = ScaleReading(4.2, "lb", True)
    _find_button(at, label="Meat").click().run()

    assert not at.exception
    assert not _has_manual_dialog(at)
    assert _has_temp_dialog(at)
    assert at.session_state["show_manual_entry_dialog"] is False
    assert at.session_state["manual_entry_type_info"] is None


def test_manual_dialog_validation_and_save_entry_flow(app_harness):
    """Validation errors keep the dialog open; saving a valid weight logs and closes cleanly."""
    at, _ = app_harness

    _find_button(at, label="Produce").click().run()
    assert _has_manual_dialog(at)

    # Clicking Save with weight 0.0 shows an error and keeps dialog open
    _find_button(at, key="save_manual").click().run()
    assert not at.exception
    assert _has_manual_dialog(at)
    assert any("greater than 0" in err.value for err in at.error)
    assert logger_core.get_recent_entries(10) == []

    # Enter valid weight and save
    at.number_input(key="manual_weight_input").set_value(3.7).run()
    assert _has_manual_dialog(at)
    _find_button(at, key="save_manual").click().run()

    assert not at.exception
    assert not _has_manual_dialog(at)
    assert at.session_state["show_manual_entry_dialog"] is False
    assert at.session_state["manual_entry_type_info"] is None

    entries = logger_core.get_recent_entries(10)
    assert len(entries) == 1
    assert entries[0]["type"] == "Produce"
    assert entries[0]["weight_lb"] == pytest.approx(3.7)


def test_manual_dialog_cancel_closes_without_logging(app_harness):
    """Clicking Cancel closes the manual dialog without logging and keeps it closed."""
    at, _ = app_harness

    _find_button(at, label="Produce").click().run()
    assert _has_manual_dialog(at)

    _find_button(at, key="cancel_manual").click().run()

    assert not at.exception
    assert not _has_manual_dialog(at)
    assert at.session_state["show_manual_entry_dialog"] is False
    assert at.session_state["manual_entry_type_info"] is None
    assert logger_core.get_recent_entries(10) == []


def test_manual_dialog_save_with_temperature_type(app_harness):
    """Manual entry for a temperature-tracked food type logs weight and temperatures."""
    at, _ = app_harness

    _find_button(at, label="Meat").click().run()
    assert _has_manual_dialog(at)

    at.number_input(key="manual_weight_input").set_value(8.4).run()
    at.number_input(key="manual_temp_pickup_input").set_value(39.0).run()
    at.number_input(key="manual_temp_dropoff_input").set_value(37.0).run()
    _find_button(at, key="save_manual").click().run()

    assert not at.exception
    assert not _has_manual_dialog(at)

    entries = logger_core.get_recent_entries(10)
    assert len(entries) == 1
    assert entries[0]["type"] == "Meat"
    assert entries[0]["weight_lb"] == pytest.approx(8.4)
    assert entries[0]["temp_pickup_f"] == pytest.approx(39.0)
    assert entries[0]["temp_dropoff_f"] == pytest.approx(37.0)


def test_dismissed_temp_dialog_does_not_block_subsequent_manual_dialog(app_harness):
    """Dismissing the temperature dialog via X must not collide with a subsequent manual dialog."""
    at, fake_scale = app_harness

    fake_scale.get_latest.return_value = ScaleReading(4.0, "lb", True)
    fake_scale.read_stable_weight.return_value = ScaleReading(4.0, "lb", True)
    _find_button(at, label="Meat").click().run()
    assert not at.exception
    assert _has_temp_dialog(at)

    # Dismiss temperature dialog via X, then click Produce when scale reads 0.0
    fake_scale.get_latest.return_value = ScaleReading(0.0, "lb", True)
    fake_scale.read_stable_weight.return_value = ScaleReading(0.0, "lb", True)
    _find_button(at, label="Produce").click().run()

    assert not at.exception
    assert not _has_temp_dialog(at)
    assert _has_manual_dialog(at)
