"""Integración FastAPI de móvil y long polling, sin llaves de terceros ni red."""
from datetime import datetime, timedelta
import shutil

import pytest
from fastapi.testclient import TestClient

from config import ROOT, Settings
from capri_core.main import create_app
from capri_core.telemetry.fuzzy_logic import FuzzyEngine

HEADERS = {"X-API-Key": "offline-phase3-key"}
MOBILE = {"battery_level": 14, "is_charging": False, "gps_location": "19.4326,-99.1332", "heart_rate": 75}


class NoopEditor:
    async def validate_and_recover(self):
        return True


@pytest.fixture
def mobile_app(tmp_path):
    psyche = tmp_path / "psyche"
    psyche.mkdir()
    for name in ("core_directives.json", "psyche_state.json"):
        shutil.copy2(ROOT / "capri_core" / "psyche" / name, psyche / name)
    return create_app(Settings(api_key=HEADERS["X-API-Key"], data_dir=tmp_path / "data", psyche_dir=psyche),
                      editor=NoopEditor(), enable_background=False)


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "incorrect"}, [("X-API-Key", "offline-phase3-key"), ("X-API-Key", "offline-phase3-key")]])
def test_mobile_and_events_both_require_single_correct_key(mobile_app, headers):
    with TestClient(mobile_app) as client:
        assert client.post("/api/telemetry/mobile", json=MOBILE, headers=headers).status_code == 401
        assert client.get("/api/events?wait_seconds=0", headers=headers).status_code == 401


def test_mobile_alert_arrives_on_events_without_chat(mobile_app):
    with TestClient(mobile_app) as client:
        posted = client.post("/api/telemetry/mobile", json=MOBILE, headers=HEADERS)
        assert posted.status_code == 200
        assert posted.json()["events"]
        queued = client.get("/api/events?wait_seconds=0", headers=HEADERS)
        assert queued.status_code == 200
        event = queued.json()["events"][0]
        assert event["id"] == posted.json()["events"][0]["id"]
        assert MOBILE["gps_location"] not in repr(queued.json())
        assert mobile_app.state.last_mobile_telemetry["battery_level"] == 14
        assert client.portal.call(mobile_app.state.memory.list_all) == []
        duplicate = client.post("/api/telemetry/mobile", json=MOBILE, headers=HEADERS)
        assert not duplicate.json()["events"]
        cursor = queued.json()["cursor"]
        after = client.get("/api/events", params={"after": cursor, "stream_id": queued.json()["stream_id"], "wait_seconds": 0}, headers=HEADERS)
        assert after.json()["events"] == []
        assert queued.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("change", [
    {"battery_level": -1}, {"battery_level": 101}, {"battery_level": True}, {"battery_level": "14"},
    {"is_charging": 1}, {"is_charging": "false"}, {"heart_rate": 19}, {"heart_rate": 251},
    {"heart_rate": 75.0}, {"gps_location": ""}, {"gps_location": 123}, {"gps_location": "91,-99"},
    {"unexpected": "x"},
])
def test_mobile_payload_strict_and_bounded(mobile_app, change):
    with TestClient(mobile_app) as client:
        result = client.post("/api/telemetry/mobile", json={**MOBILE, **change}, headers=HEADERS)
        assert result.status_code == 422
        assert mobile_app.state.last_mobile_telemetry is None


@pytest.mark.parametrize("query", ["after=-1", "wait_seconds=26", "wait_seconds=-1"])
def test_long_poll_arguments_validated(mobile_app, query):
    with TestClient(mobile_app) as client:
        assert client.get("/api/events?" + query, headers=HEADERS).status_code == 422


@pytest.mark.parametrize("value", ["NaN", "inf", "-inf"])
def test_long_poll_rejects_non_finite_wait(mobile_app, value):
    with TestClient(mobile_app) as client:
        assert client.get("/api/events", params={"wait_seconds": value}, headers=HEADERS).status_code == 422
