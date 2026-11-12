"""Política emocional de voz, sin un LLM remoto ni credenciales reales."""
from pathlib import Path
import json
import shutil

import pytest
from fastapi.testclient import TestClient

from config import ROOT, Settings
from cognitive import CognitiveResponse, FakeProvider, FallbackEngine
from capri_core.main import create_app
from capri_core.psyche.prompt_builder import build_system_prompt, WPP_BLOCK


@pytest.fixture
def emotional_psyche(tmp_path):
    psyche = tmp_path / "psyche"
    psyche.mkdir()
    for name in ("core_directives.json", "psyche_state.json"):
        shutil.copy2(ROOT / "capri_core" / "psyche" / name, psyche / name)
    return psyche


@pytest.mark.parametrize("arousal,high", [(0.699, False), (0.7, True), (1.0, True), (-1.0, False)])
def test_policy_threshold_keeps_wpp_literal(emotional_psyche, arousal, high):
    path = emotional_psyche / "psyche_state.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["vad"]["arousal"] = arousal
    path.write_text(json.dumps(data), encoding="utf-8")
    prompt = build_system_prompt(emotional_psyche)
    assert ("ACTIVACIÓN_ALTA" in prompt) is high
    assert WPP_BLOCK in prompt
    assert prompt.count(WPP_BLOCK) == 1
    assert "<voice_note>texto</voice_note>" in prompt


def test_threshold_can_be_configured(emotional_psyche):
    prompt = build_system_prompt(emotional_psyche, voice_arousal_threshold=0.0)
    assert "ACTIVACIÓN_ALTA" in prompt


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 1.1, -1.1])
def test_invalid_voice_threshold_is_rejected(emotional_psyche, value):
    with pytest.raises(ValueError):
        build_system_prompt(emotional_psyche, voice_arousal_threshold=value)


class NoopEditor:
    async def validate_and_recover(self):
        return True


class TaggedProvider(FakeProvider):
    async def generate(self, system_prompt, messages, tools=None):
        self.prompt = system_prompt
        return CognitiveResponse(text="Visual. <voice_note>Solo audio.</voice_note>", provider="fake")


def test_chat_preserves_llm_tag_and_voice_metadata(emotional_psyche, tmp_path):
    state_path = emotional_psyche / "psyche_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["vad"]["arousal"] = 0.8
    state_path.write_text(json.dumps(state), encoding="utf-8")
    settings = Settings(api_key="test-key", data_dir=tmp_path / "data", psyche_dir=emotional_psyche)
    provider = TaggedProvider()
    app = create_app(settings, engine=FallbackEngine(None, provider), editor=NoopEditor(), enable_background=False)
    with TestClient(app) as client:
        response = client.post("/api/chat", json={"message": "hola"}, headers={"X-API-Key": "test-key"})
        assert response.status_code == 200
        assert "<voice_note>Solo audio.</voice_note>" in response.json()["reply"]
        assert response.json()["voice"]["segments"][0]["text"] == "Solo audio."
        assert "ACTIVACIÓN_ALTA" in provider.prompt
