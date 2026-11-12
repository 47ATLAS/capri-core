"""Broker y router FastAPI para telemetría local de Capri."""
from __future__ import annotations

import asyncio
import copy
import time
import uuid
from collections import deque
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Query, Response

from .fuzzy_logic import FuzzyEngine, MobileTelemetryPayload, TelemetryPayload


class EventBroker:
    """Cola acotada, no destructiva y con long-poll para eventos locales.

    Cada instancia tiene un stream UUID opaco. Los eventos retenidos sólo
    contienen los cinco campos de evento permitidos; no se copian GPS,
    biometría, contexto ni credenciales. La retención combina TTL y capacidad,
    y los cursores vencidos se marcan como `reset` en vez de atascar el cliente.
    """

    _EVENT_FIELDS = frozenset({"phase", "kind", "text", "requires_voice", "critical"})
    _PAGE_SIZE = 100

    def __init__(
        self,
        max_events: int = 100,
        ttl_seconds: float = 900.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if max_events <= 0:
            raise ValueError("max_events debe ser positivo")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds debe ser positivo")
        self.max_events = max_events
        self.ttl_seconds = float(ttl_seconds)
        self._clock = clock or time.monotonic
        self.stream_id = str(uuid.uuid4())
        self._next_id = 1
        self._events: deque[dict[str, Any]] = deque()
        self._condition = asyncio.Condition()
        self._closed = False

    async def publish(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Publicar eventos y devolver copias con id entero y stream UUID."""

        if not isinstance(events, list):
            raise TypeError("events debe ser una lista")
        async with self._condition:
            if self._closed:
                raise RuntimeError("EventBroker cerrado")
            now = float(self._clock())
            self._prune_locked(now)
            published: list[dict[str, Any]] = []
            for event in events:
                if not isinstance(event, dict):
                    raise TypeError("cada evento debe ser un diccionario")
                safe_event = {
                    key: copy.deepcopy(event[key])
                    for key in self._EVENT_FIELDS
                    if key in event
                }
                safe_event["id"] = self._next_id
                safe_event["stream_id"] = self.stream_id
                self._next_id += 1
                self._events.append({"event": safe_event, "published_at": now})
                published.append(copy.deepcopy(safe_event))
            while len(self._events) > self.max_events:
                self._events.popleft()
            if published:
                self._condition.notify_all()
            return published

    async def poll(
        self,
        after: int = 0,
        stream_id: str | None = None,
        wait_seconds: float = 25,
    ) -> dict[str, Any]:
        """Leer eventos posteriores a `after`, esperando como máximo 25 segundos."""

        if not isinstance(after, int) or isinstance(after, bool) or after < 0:
            raise ValueError("after debe ser un entero no negativo")
        if stream_id is not None and len(stream_id) > 100:
            raise ValueError("stream_id excede 100 caracteres")
        if not 0 <= wait_seconds <= 25:
            raise ValueError("wait_seconds debe estar entre 0 y 25")

        deadline = time.monotonic() + wait_seconds
        while True:
            async with self._condition:
                result, should_wait = self._snapshot_locked(after, stream_id)
                if not should_wait or self._closed or wait_seconds == 0:
                    return result
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    result, _ = self._snapshot_locked(after, stream_id)
                    return result
                try:
                    await asyncio.wait_for(self._condition.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    result, _ = self._snapshot_locked(after, stream_id)
                    return result

    async def close(self) -> None:
        """Cerrar el broker y despertar a todos los lectores bloqueados."""

        async with self._condition:
            self._closed = True
            self._condition.notify_all()

    def _prune_locked(self, now: float) -> None:
        while self._events and now - float(self._events[0]["published_at"]) >= self.ttl_seconds:
            self._events.popleft()

    def _snapshot_locked(
        self,
        after: int,
        stream_id: str | None,
    ) -> tuple[dict[str, Any], bool]:
        """Crear una respuesta y señalar si todavía conviene esperar."""

        self._prune_locked(float(self._clock()))
        latest = self._next_id - 1
        if stream_id is not None and stream_id != self.stream_id:
            selected = [copy.deepcopy(item["event"]) for item in self._events][:self._PAGE_SIZE]
            return {
                "stream_id": self.stream_id,
                "events": selected,
                "cursor": int(selected[-1]["id"]) if selected else latest,
                "reset": True,
            }, False
        if after > latest:
            return {
                "stream_id": self.stream_id,
                "events": [],
                "cursor": latest,
                "reset": True,
            }, False

        retained = list(self._events)
        if not retained:
            missing_history = latest > after
            return {
                "stream_id": self.stream_id,
                "events": [],
                "cursor": latest if missing_history else after,
                "reset": missing_history,
            }, not missing_history and after == latest

        oldest = int(retained[0]["event"]["id"])
        reset = after < oldest - 1
        selected = [
            copy.deepcopy(item["event"])
            for item in retained
            if int(item["event"]["id"]) > after
        ][: self._PAGE_SIZE]
        cursor = int(selected[-1]["id"]) if selected else after
        return {
            "stream_id": self.stream_id,
            "events": selected,
            "cursor": cursor,
            "reset": reset,
        }, not selected and not reset and after == latest


# La función mantiene la firma histórica y deja la publicación al orquestador.
def build_telemetry_router(engine: FuzzyEngine, broker: EventBroker | None = None) -> APIRouter:
    """Construir rutas Tasker/móvil sin autenticación ni publicación duplicada."""

    router = APIRouter()

    @router.post("/api/telemetry/tasker")
    async def receive_tasker_telemetry(payload: TelemetryPayload) -> dict[str, Any]:
        """Validar y entregar un heartbeat desktop al motor."""

        return await engine.ingest(payload)

    @router.post("/api/telemetry/mobile")
    async def receive_mobile_telemetry(payload: MobileTelemetryPayload) -> dict[str, Any]:
        """Validar y entregar una muestra móvil al motor sin publicar eventos."""

        return await engine.ingest_mobile(payload)

    if broker is not None:

        @router.get("/api/events")
        async def receive_events(
            response: Response,
            after: int = Query(default=0, ge=0),
            stream_id: str | None = Query(default=None, max_length=100),
            wait_seconds: float = Query(default=25, ge=0, le=25, allow_inf_nan=False),
        ) -> dict[str, Any]:
            """Leer eventos sin destruirlos y con caché HTTP desactivada."""

            response.headers["Cache-Control"] = "no-store"
            return await broker.poll(after=after, stream_id=stream_id, wait_seconds=wait_seconds)

    return router


__all__ = [
    "EventBroker",
    "MobileTelemetryPayload",
    "TelemetryPayload",
    "build_telemetry_router",
]
