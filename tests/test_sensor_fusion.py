"""Separación y selección de sensores físicos móvil/escritorio con reloj determinista."""
from datetime import datetime, timedelta

import pytest

from capri_core.telemetry.fuzzy_logic import FuzzyEngine, MobileTelemetryPayload, TelemetryPayload


def mobile(**changes):
    return MobileTelemetryPayload(**{
        "battery_level": 80, "is_charging": True, "gps_location": "19.4,-99.1", "heart_rate": 55, **changes})


@pytest.mark.asyncio
async def test_mobile_sensors_pause_sleep_without_desktop_snapshot():
    now = datetime(2026, 11, 12, 1)
    fuzzy = FuzzyEngine(clock=lambda: now)
    first = await fuzzy.ingest_mobile(mobile())
    assert first["timer_paused"] and first["sleep_probability"] == 0.95
    now += timedelta(hours=1)
    state = await fuzzy.evaluate()
    assert state["inactivity_hours"] == 0


@pytest.mark.asyncio
async def test_desktop_app_snapshot_does_not_erase_mobile_sleep_sample():
    now = datetime(2026, 11, 12, 1)
    fuzzy = FuzzyEngine(clock=lambda: now)
    await fuzzy.ingest_mobile(mobile())
    now += timedelta(minutes=30)
    state = await fuzzy.ingest(TelemetryPayload(active_app="PDF", active_app_hours=0.5))
    assert state["timer_paused"] and state["inactivity_hours"] == 0
    assert fuzzy.latest_mobile_state["is_charging"] and fuzzy.latest_mobile_state["heart_rate"] == 55


@pytest.mark.asyncio
async def test_new_mobile_sample_does_not_reinterpret_prior_interval():
    now = datetime(2026, 11, 12, 0)
    fuzzy = FuzzyEngine(clock=lambda: now)
    await fuzzy.ingest_mobile(mobile(is_charging=False, heart_rate=75))
    now += timedelta(hours=1)
    result = await fuzzy.ingest_mobile(mobile())
    assert result["inactivity_hours"] == 1 and result["timer_paused"]
    now += timedelta(hours=1)
    result = await fuzzy.ingest_mobile(mobile(is_charging=False, heart_rate=75))
    assert result["inactivity_hours"] == 1 and not result["timer_paused"]


@pytest.mark.asyncio
async def test_mobile_sleep_ends_at_six_even_without_intermediate_evaluation():
    now = datetime(2026, 11, 12, 1)
    fuzzy = FuzzyEngine(clock=lambda: now)
    await fuzzy.ingest_mobile(mobile())
    now += timedelta(hours=6)
    state = await fuzzy.evaluate()
    assert state["inactivity_hours"] == 1 and not state["timer_paused"]


@pytest.mark.asyncio
async def test_mobile_sample_expiry_is_not_refreshed_by_desktop():
    now = datetime(2026, 11, 12, 0)
    fuzzy = FuzzyEngine(clock=lambda: now, sleep_telemetry_max_age_minutes=60)
    await fuzzy.ingest_mobile(mobile())
    now += timedelta(minutes=30)
    await fuzzy.ingest(TelemetryPayload(active_app="PDF"))
    now += timedelta(minutes=60)
    state = await fuzzy.evaluate()
    assert not state["timer_paused"] and state["inactivity_hours"] == pytest.approx(0.5)
