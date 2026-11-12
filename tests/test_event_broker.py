"""Pruebas offline de retención, replay y long-poll del broker."""
from __future__ import annotations

import asyncio

import pytest

from capri_core.telemetry.webhook_receiver import EventBroker


class FrozenClock:
    """Reloj monotónico controlable para TTL determinista."""

    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def event(kind: str = "inactivity", **extra: object) -> dict[str, object]:
    """Evento con campos autorizados y un campo sensible para comprobar filtrado."""

    result: dict[str, object] = {
        "phase": 1,
        "kind": kind,
        "text": "Evento local",
        "requires_voice": False,
        "critical": False,
        "gps_location": "19.4,-99.1",
        "heart_rate": 200,
    }
    result.update(extra)
    return result


@pytest.mark.asyncio
async def test_publish_filtra_campos_y_poll_es_replay_no_destructivo() -> None:
    """Publicar asigna IDs/stream y dos lecturas con el mismo cursor coinciden."""

    clock = FrozenClock()
    broker = EventBroker(clock=clock)
    published = await broker.publish([event(), event("low_battery")])
    assert [item["id"] for item in published] == [1, 2]
    assert all(item["stream_id"] == broker.stream_id for item in published)
    assert "gps_location" not in published[0]
    assert "heart_rate" not in published[0]

    first = await broker.poll(after=0, stream_id=broker.stream_id, wait_seconds=0)
    replay = await broker.poll(after=0, stream_id=broker.stream_id, wait_seconds=0)
    assert first == replay
    assert first["cursor"] == 2
    assert [item["id"] for item in first["events"]] == [1, 2]

    published[0]["text"] = "mutado fuera"
    again = await broker.poll(after=0, stream_id=broker.stream_id, wait_seconds=0)
    assert again["events"][0]["text"] == "Evento local"


@pytest.mark.asyncio
async def test_ttl_capacidad_y_cursores_fuera_de_retencion_marcan_reset() -> None:
    """Los huecos de TTL y capacidad entregan watermark y reset controlados."""

    clock = FrozenClock()
    broker = EventBroker(max_events=2, ttl_seconds=10, clock=clock)
    await broker.publish([event("one"), event("two")])
    await broker.publish([event("three")])
    capacity_gap = await broker.poll(after=0, stream_id=broker.stream_id, wait_seconds=0)
    assert capacity_gap["reset"] is True
    assert capacity_gap["cursor"] == 3
    assert [item["id"] for item in capacity_gap["events"]] == [2, 3]

    clock.advance(11)
    await broker.publish([event("four")])
    ttl_gap = await broker.poll(after=1, stream_id=broker.stream_id, wait_seconds=0)
    assert ttl_gap["reset"] is True
    assert ttl_gap["cursor"] == 4
    assert [item["id"] for item in ttl_gap["events"]] == [4]

    future = await broker.poll(after=999, stream_id=broker.stream_id, wait_seconds=0)
    assert future["reset"] is True
    assert future["cursor"] == 4
    mismatch = await broker.poll(after=0, stream_id="otro-stream", wait_seconds=0)
    assert mismatch["reset"] is True
    assert mismatch["stream_id"] == broker.stream_id


@pytest.mark.asyncio
async def test_long_poll_despierta_con_publish_y_close_y_cancela_limpiamente() -> None:
    """La condición despierta tanto por publicación como por cierre/cancelación."""

    broker = EventBroker()
    waiter = asyncio.create_task(broker.poll(after=0, wait_seconds=2))
    await asyncio.sleep(0)
    await broker.publish([event("wake")])
    result = await waiter
    assert [item["kind"] for item in result["events"]] == ["wake"]

    cancelled = asyncio.create_task(broker.poll(after=result["cursor"], wait_seconds=2))
    await asyncio.sleep(0)
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled

    shutdown_waiter = asyncio.create_task(broker.poll(after=result["cursor"], wait_seconds=2))
    await asyncio.sleep(0)
    await broker.close()
    shutdown = await shutdown_waiter
    assert shutdown["events"] == []
    with pytest.raises(RuntimeError):
        await broker.publish([event("after-close")])


@pytest.mark.asyncio
async def test_new_client_epoch_replays_retained_events_instead_of_skipping():
    broker = EventBroker()
    await broker.publish([event("one"), event("two")])
    result = await broker.poll(after=999, stream_id="old-server-or-new-client", wait_seconds=0)
    assert result["reset"] is True
    assert [item["kind"] for item in result["events"]] == ["one", "two"]
    assert result["cursor"] == 2
