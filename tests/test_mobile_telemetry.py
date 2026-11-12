"""Pruebas offline de la telemetría móvil y su aislamiento desktop."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest
from pydantic import ValidationError

from capri_core.telemetry.fuzzy_logic import (
    FuzzyEngine,
    Location,
    MobileTelemetryPayload,
    TelemetryPayload,
)


class FrozenClock:
    """Reloj mutable para no esperar tiempo real en las pruebas."""

    def __init__(self, value: datetime) -> None:
        self.value = value

    def __call__(self) -> datetime:
        return self.value

    def advance(self, **kwargs: int) -> None:
        self.value += timedelta(**kwargs)


def mobile_payload(**overrides: object) -> MobileTelemetryPayload:
    """Crear una muestra móvil válida para cada caso."""

    values: dict[str, object] = {
        "battery_level": 80,
        "is_charging": False,
        "gps_location": "IPN",
        "heart_rate": 70,
    }
    values.update(overrides)
    return MobileTelemetryPayload(**values)


def test_mobile_payload_es_strict_bounded_y_rechaza_coercion() -> None:
    """Los campos obligatorios son estrictos y el modelo prohíbe extras."""

    valid = mobile_payload()
    assert valid.battery_level == 80
    with pytest.raises(ValidationError):
        mobile_payload(battery_level=True)
    with pytest.raises(ValidationError):
        mobile_payload(is_charging=0)
    with pytest.raises(ValidationError):
        mobile_payload(heart_rate="70")
    with pytest.raises(ValidationError):
        mobile_payload(extra="no permitido")
    with pytest.raises(ValidationError):
        mobile_payload(battery_level=101)
    with pytest.raises(ValidationError):
        mobile_payload(gps_location="19.4,no-num")
    with pytest.raises(ValidationError):
        mobile_payload(gps_location="91,0")
    with pytest.raises(ValidationError):
        mobile_payload(gps_location=" ")


@pytest.mark.asyncio
async def test_bateria_baja_es_una_alerta_hasta_rearme() -> None:
    """La alerta menor de 15% se deduplica hasta cargar o recuperar nivel."""

    clock = FrozenClock(datetime(2026, 1, 1, 8, 0))
    engine = FuzzyEngine(clock=clock)

    first = await engine.ingest_mobile(mobile_payload(battery_level=14))
    assert [event["kind"] for event in first["events"]] == ["low_battery"]
    duplicate = await engine.ingest_mobile(mobile_payload(battery_level=10))
    assert not any(event["kind"] == "low_battery" for event in duplicate["events"])

    await engine.ingest_mobile(mobile_payload(battery_level=10, is_charging=True))
    rearmed = await engine.ingest_mobile(mobile_payload(battery_level=14, is_charging=False))
    assert sum(event["kind"] == "low_battery" for event in rearmed["events"]) == 1

    await engine.ingest_mobile(mobile_payload(battery_level=15))
    rearmed_by_level = await engine.ingest_mobile(mobile_payload(battery_level=14))
    assert sum(event["kind"] == "low_battery" for event in rearmed_by_level["events"]) == 1


@pytest.mark.asyncio
async def test_gps_primer_punto_jitter_salto_cooldown_y_reloj_regresivo() -> None:
    """El cálculo usa haversine, ignora jitter y no alerta con tiempo inválido."""

    clock = FrozenClock(datetime(2026, 1, 1, 8, 0))
    engine = FuzzyEngine(clock=clock)
    await engine.ingest_mobile(mobile_payload(gps_location="0,0"))
    clock.advance(seconds=60)
    jitter = await engine.ingest_mobile(mobile_payload(gps_location="0,0.005"))
    assert not any(event["kind"] == "location_jump" for event in jitter["events"])

    clock.advance(seconds=60)
    jumped = await engine.ingest_mobile(mobile_payload(gps_location="0,0.04"))
    assert sum(event["kind"] == "location_jump" for event in jumped["events"]) == 1
    assert "0,0.04" not in jumped["events"][0]["text"]

    clock.advance(seconds=60)
    cooldown = await engine.ingest_mobile(mobile_payload(gps_location="0,0.08"))
    assert not any(event["kind"] == "location_jump" for event in cooldown["events"])

    clock.advance(seconds=241)
    after_cooldown = await engine.ingest_mobile(mobile_payload(gps_location="0,0.12"))
    assert sum(event["kind"] == "location_jump" for event in after_cooldown["events"]) == 1

    clock.value -= timedelta(minutes=5)
    backward = await engine.ingest_mobile(mobile_payload(gps_location="0,0.20"))
    assert not any(event["kind"] == "location_jump" for event in backward["events"])


@pytest.mark.asyncio
async def test_movil_no_sobrescribe_desktop_sueno_inactividad_ni_contexto() -> None:
    """El estado y el pulso móvil no sustituyen Tasker ni borran IPN conocido."""

    clock = FrozenClock(datetime(2026, 1, 1, 1, 0))
    engine = FuzzyEngine(clock=clock)
    desktop = TelemetryPayload(location=Location.IPN, charging=True, heart_rate=50)
    await engine.ingest(desktop)
    desktop_at = engine._last_telemetry_at
    await engine.ingest_mobile(mobile_payload(heart_rate=120, gps_location="desconocido"))

    assert engine._last_payload is desktop
    assert engine._last_telemetry_at == desktop_at
    assert engine.latest_mobile_state is not None
    assert engine.latest_mobile_state["heart_rate"] == 120
    assert engine.latest_mobile_state["location_context"] == "ipn"
    assert engine.received_at == clock.value.replace(tzinfo=engine._timezone)
    assert engine._sleep_conditions() is False
