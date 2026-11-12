import pytest

from config import Settings


def test_api_key_required():
    with pytest.raises(ValueError, match="CAPRI_API_KEY"):
        Settings(api_key="")


def test_no_other_keys_required():
    settings = Settings(api_key="test-key")
    assert not settings.cloud_api_key and not settings.mem0_api_key
    assert not settings.elevenlabs_api_key and not settings.backup_key
    assert "test-key" not in repr(settings)


def test_env_file_and_process_priority(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("CAPRI_API_KEY=file-key\nCAPRI_ENV=dev\nCAPRI_ENGINE=fake\n", encoding="utf-8")
    monkeypatch.delenv("CAPRI_API_KEY", raising=False)
    monkeypatch.delenv("CAPRI_ENV", raising=False)
    monkeypatch.delenv("CAPRI_ENGINE", raising=False)
    assert Settings.from_env(path).api_key == "file-key"
    monkeypatch.setenv("CAPRI_API_KEY", "env-key")
    assert Settings.from_env(path).api_key == "env-key"


def test_fake_forbidden_in_production():
    with pytest.raises(ValueError):
        Settings(api_key="test", environment="prod", cognitive_provider="fake")


@pytest.mark.parametrize("change", [
    {"voice_arousal_threshold": float("nan")}, {"voice_arousal_threshold": 1.1},
    {"gps_jump_km": 0}, {"gps_jump_window_seconds": -1},
    {"event_ttl_seconds": float("inf")}, {"event_max_count": 0},
])
def test_phase3_configuration_limits(change):
    with pytest.raises(ValueError):
        Settings(api_key="test-only", **change)


def test_phase3_defaults_and_env_override(tmp_path, monkeypatch):
    for key in ("CAPRI_API_KEY", "CAPRI_VOICE_AROUSAL_THRESHOLD", "CAPRI_GPS_JUMP_KM", "CAPRI_GPS_JUMP_WINDOW_SECONDS", "CAPRI_EVENT_MAX_COUNT", "CAPRI_EVENT_TTL_SECONDS"):
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / ".env"
    path.write_text("CAPRI_API_KEY=offline-only\nCAPRI_VOICE_AROUSAL_THRESHOLD=0.8\nCAPRI_GPS_JUMP_KM=4\n", encoding="utf-8")
    settings = Settings.from_env(path)
    assert settings.voice_arousal_threshold == 0.8 and settings.gps_jump_km == 4
    assert settings.gps_jump_window_seconds == 300
    assert settings.event_max_count == 100 and settings.event_ttl_seconds == 900
