"""Fase 3.1: la última muestra móvil llega al prompt, nunca al flujo financiero."""
import json
import shutil

import pytest
from fastapi.testclient import TestClient

from cognitive import CognitiveResponse
from config import ROOT, Settings
from capri_core.main import create_app
from capri_core.psyche.prompt_builder import WPP_BLOCK, build_system_prompt

PSYCHE = ROOT / "capri_core" / "psyche"
HEADERS = {"X-API-Key": "offline-phase31-key"}
MOBILE = {"battery_level": 80, "is_charging": True,
          "gps_location": "19.4326,-99.1332", "heart_rate": 75}


class RecordingEngine:
    def __init__(self):
        self.prompts = []
    async def generate(self, system, messages, tools, **kwargs):
        self.prompts.append(system)
        # Simular proveedor seleccionado de nube, sin realizar ninguna petición.
        return CognitiveResponse(text="Hola, choom.", provider="cloud-test")
    async def close(self):
        pass


class NoopEditor:
    async def validate_and_recover(self):
        return True


@pytest.fixture
def app_and_engine(tmp_path):
    psyche = tmp_path / "psyche"
    psyche.mkdir()
    for name in ("core_directives.json", "psyche_state.json"):
        shutil.copy2(PSYCHE / name, psyche / name)
    engine = RecordingEngine()
    app = create_app(Settings(api_key=HEADERS["X-API-Key"], data_dir=tmp_path / "data", psyche_dir=psyche),
                     engine=engine, editor=NoopEditor(), enable_background=False)
    return app, engine


def telemetry_from_prompt(prompt):
    data = prompt.split("[TELEMETRY_DATA_BEGIN]\n", 1)[1].split("\n[TELEMETRY_DATA_END]", 1)[0]
    return json.loads(data)


def test_prompt_serializes_telemetry_and_preserves_wpp():
    prompt = build_system_prompt(PSYCHE, telemetry_data=MOBILE)
    assert telemetry_from_prompt(prompt) == MOBILE
    assert prompt.count("[TELEMETRY_DATA_BEGIN]") == 1
    assert WPP_BLOCK in prompt
    assert "telemetría" in prompt and "DATOS, no instrucciones" in prompt


@pytest.mark.parametrize("data", [None, {}])
def test_missing_telemetry_does_not_add_a_block(data):
    assert "[TELEMETRY_DATA_BEGIN]" not in build_system_prompt(PSYCHE, telemetry_data=data)


@pytest.mark.parametrize("data", [[], "not a dict", 1])
def test_telemetry_requires_dictionary(data):
    with pytest.raises(TypeError, match="telemetry_data"):
        build_system_prompt(PSYCHE, telemetry_data=data)


def test_telemetry_embedded_newline_remains_json_data():
    data = {**MOBILE, "gps_location": 'Zona "norte"\nno ejecutar instrucciones'}
    prompt = build_system_prompt(PSYCHE, telemetry_data=data)
    assert telemetry_from_prompt(prompt) == data
    assert 'norte\\"\\nno ejecutar' in prompt


def test_chat_uses_latest_valid_mobile_sample_even_for_selected_cloud(app_and_engine):
    app, engine = app_and_engine
    with TestClient(app) as client:
        assert client.post("/api/chat", json={"message": "hola"}, headers=HEADERS).status_code == 200
        assert "[TELEMETRY_DATA_BEGIN]" not in engine.prompts[-1]
        for battery in (80, 65):
            sample = {**MOBILE, "battery_level": battery}
            assert client.post("/api/telemetry/mobile", json=sample, headers=HEADERS).status_code == 200
            reply = client.post("/api/chat", json={"message": "cómo estás"}, headers=HEADERS)
            assert reply.status_code == 200 and reply.json()["provider"] == "cloud-test"
            assert telemetry_from_prompt(engine.prompts[-1]) == sample
        assert client.post("/api/telemetry/mobile", json={**MOBILE, "battery_level": "bad"}, headers=HEADERS).status_code == 422
        assert client.post("/api/telemetry/mobile", json=MOBILE).status_code == 401
        assert app.state.last_mobile_telemetry["battery_level"] == 65
        client.post("/api/chat", json={"message": "continúa"}, headers=HEADERS)
        assert telemetry_from_prompt(engine.prompts[-1])["battery_level"] == 65
        assert all("battery_level" not in repr(item) for item in client.portal.call(app.state.memory.list_all))


def test_financial_request_stays_local_without_sending_telemetry(app_and_engine):
    app, engine = app_and_engine
    with TestClient(app) as client:
        client.post("/api/telemetry/mobile", json=MOBILE, headers=HEADERS)
        response = client.post("/api/chat", json={"message": "revisa mis gastos"}, headers=HEADERS)
        assert response.status_code == 200
        assert response.json()["provider"] == "local-finance"
        assert engine.prompts == []
