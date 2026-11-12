"""Inferencia temporal y validación local de telemetría de Capri.

Este módulo no hace llamadas de red ni invoca modelos externos. La telemetría
móvil se conserva en memoria de la instancia y no sustituye el snapshot de
Tasker que alimenta las reglas históricas de sueño y actividad.
"""
from __future__ import annotations

import asyncio
import math
import re
import unicodedata
from collections.abc import Callable
from datetime import datetime, time, timedelta
from enum import Enum
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator


class Location(str, Enum):
    """Etiquetas suministradas por Tasker, sin geocercas inventadas."""

    OTHER = "other"
    IPN = "ipn"
    SPORTS = "sports"


class TelemetryPayload(BaseModel):
    """Snapshot desktop; los campos omitidos conservan sus valores por defecto."""

    model_config = ConfigDict(extra="forbid")

    location: Location = Location.OTHER
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    battery_percent: StrictInt | None = Field(default=None, ge=0, le=100)
    charging: StrictBool = False
    heart_rate: StrictInt | None = Field(default=None, ge=20, le=250)
    active_app: str | None = Field(default=None, max_length=120)
    active_app_hours: float = Field(default=0.0, ge=0, le=168)
    activity: StrictBool = False


_COORDINATE_PAIR = re.compile(
    r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)\s+[+-]?(?:\d+(?:\.\d*)?|\.\d+)$"
)
_SINGLE_NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_UNKNOWN_LOCATION_LABELS = {
    "",
    "unknown",
    "desconocido",
    "desconocida",
    "sin gps",
    "gps unavailable",
    "unavailable",
    "none",
    "null",
    "na",
    "n/a",
}


def _parse_mobile_location(value: str) -> tuple[float, float] | str:
    """Validar una coordenada `lat,lon` o devolver una etiqueta acotada.

    Una coma hace inequívoca la intención de coordenada: sus dos componentes
    deben ser números finitos y estar dentro de los rangos geográficos. Las
    etiquetas no se convierten en coordenadas ni producen alertas de distancia.
    """

    candidate = value.strip()
    if "," in candidate:
        parts = [part.strip() for part in candidate.split(",")]
        if len(parts) != 2 or not all(parts):
            raise ValueError("gps_location debe tener el formato lat,lon")
        try:
            latitude, longitude = (float(part) for part in parts)
        except (TypeError, ValueError) as exc:
            raise ValueError("gps_location debe contener coordenadas numéricas") from exc
        if (
            not math.isfinite(latitude)
            or not math.isfinite(longitude)
            or not -90 <= latitude <= 90
            or not -180 <= longitude <= 180
        ):
            raise ValueError("gps_location contiene coordenadas fuera de rango")
        return latitude, longitude

    if _COORDINATE_PAIR.fullmatch(candidate) or _SINGLE_NUMBER.fullmatch(candidate):
        raise ValueError("gps_location debe usar lat,lon para coordenadas")
    if len(candidate.split()) == 2:
        try:
            float(candidate.split()[0])
            float(candidate.split()[1])
        except ValueError:
            pass
        else:
            raise ValueError("gps_location debe usar lat,lon para coordenadas")
    try:
        float(candidate)
    except ValueError:
        pass
    else:
        raise ValueError("gps_location debe usar lat,lon para coordenadas")
    if candidate.startswith(("[", "(")) or ";" in candidate:
        raise ValueError("gps_location tiene un formato de coordenada no válido")
    if not candidate:
        raise ValueError("gps_location no puede estar vacío")
    return candidate


def _validate_mobile_location(value: str) -> str:
    """Rechazar coordenadas inválidas antes de entrar al motor."""

    _parse_mobile_location(value)
    return value.strip()


class MobileTelemetryPayload(BaseModel):
    """Muestra móvil estricta y acotada, sin coerción de tipos."""

    model_config = ConfigDict(extra="forbid")

    battery_level: StrictInt = Field(ge=0, le=100)
    is_charging: StrictBool
    gps_location: StrictStr = Field(min_length=1, max_length=200)
    heart_rate: StrictInt = Field(ge=20, le=250)

    _validate_location = field_validator("gps_location")(_validate_mobile_location)


class FuzzyEngine:
    """Motor local de inactividad, sueño y eventos de telemetría.

    La telemetría desktop de Tasker sigue siendo la fuente de actividad mental,
    con sensores físicos de fallback cuando no hay una muestra móvil vigente.
    El móvil tiene prioridad para carga y pulso durante hasta seis horas
    (`sleep_telemetry_max_age_minutes`, por defecto 360 minutos). Las ventanas
    no refrescan esa muestra ni reinician inactividad o fatiga. El tiempo se
    integra antes de sustituir sensores para no inferir sueño retroactivamente.

    Los saltos GPS sólo se comparan entre coordenadas válidas, con una ventana
    de tiempo positiva de hasta `gps_jump_window_seconds`. El primer punto no
    alerta, el jitter menor a `gps_jump_km` se ignora y, después de una alerta,
    se aplica un cooldown de 300 segundos para no generar spam. Las etiquetas
    desconocidas no borran un contexto IPN/deportes ya conocido y nunca se
    convierten en geocercas.
    """

    _SLEEP_PROBABILITY = 0.95
    _FATIGUE_TEXT = "<voice_note>Deja de compilar, tu cerebro ya está frito. Cierra eso.</voice_note>"
    _GPS_ALERT_COOLDOWN_SECONDS = 300.0

    def __init__(
        self,
        timezone_name: str = "America/Mexico_City",
        low_heart_rate: int = 60,
        clock: Callable[[], datetime] | None = None,
        *,
        sleep_telemetry_max_age_minutes: float = 360.0,
        gps_jump_km: float = 2.0,
        gps_jump_window_seconds: float = 300.0,
    ) -> None:
        self._timezone = ZoneInfo(timezone_name)
        if (
            not 20 <= low_heart_rate <= 250
            or sleep_telemetry_max_age_minutes < 0
            or not math.isfinite(sleep_telemetry_max_age_minutes)
            or gps_jump_km <= 0
            or not math.isfinite(gps_jump_km)
            or gps_jump_window_seconds <= 0
            or not math.isfinite(gps_jump_window_seconds)
        ):
            raise ValueError("Parámetros temporales o GPS fuera de rango")
        self.timezone_name = timezone_name
        self.low_heart_rate = low_heart_rate
        self.sleep_telemetry_max_age = timedelta(minutes=sleep_telemetry_max_age_minutes)
        self.gps_jump_km = float(gps_jump_km)
        self.gps_jump_window_seconds = float(gps_jump_window_seconds)
        self._clock = clock or (lambda: datetime.now(self._timezone))
        self._lock = asyncio.Lock()
        started = self._coerce_datetime(self._clock())
        self._last_observed_at = started
        self._last_evaluated_at = started
        self._effective_inactivity_seconds = 0.0
        self._last_payload: TelemetryPayload | None = None
        self._last_telemetry_at: datetime | None = None
        self._emitted_phases: set[int] = set()
        self._mental_app = ""
        self._mental_fatigue_emitted = False
        self._pending_fatigue_event = False

        self.latest_mobile_state: dict[str, Any] | None = None
        self.received_at: datetime | None = None
        self._mobile_previous_coordinates: tuple[float, float] | None = None
        self._mobile_previous_coordinate_at: datetime | None = None
        self._mobile_last_location_alert_at: datetime | None = None
        self._mobile_low_battery_alerted = False
        self._mobile_context: Location = Location.OTHER
        self._sensor_received_at: datetime | None = None
        self._sensor_charging = False
        self._sensor_heart_rate: int | None = None

    async def ingest(self, payload: TelemetryPayload) -> dict[str, Any]:
        """Registrar un snapshot desktop; sólo `activity=True` reinicia inactividad."""

        if not isinstance(payload, TelemetryPayload):
            payload = TelemetryPayload.model_validate(payload)
        async with self._lock:
            now = self._monotonic_now(self._clock())
            self._advance_timer_locked(now)
            self._last_payload, self._last_telemetry_at = payload, now
            mobile_fresh = self.received_at is not None and now - self.received_at <= self.sleep_telemetry_max_age
            if not mobile_fresh:
                self._sensor_received_at = now
                self._sensor_charging, self._sensor_heart_rate = payload.charging, payload.heart_rate
            if payload.location is not Location.OTHER:
                self._mobile_context = payload.location
            if payload.activity:
                self._effective_inactivity_seconds = 0.0
                self._emitted_phases.clear()
            self._update_mental_fatigue(payload)
            return self._evaluate_locked(now)

    async def ingest_mobile(self, payload: MobileTelemetryPayload) -> dict[str, Any]:
        """Registrar una muestra móvil sin alterar el estado desktop.

        El heartbeat móvil no reinicia el contador de inactividad ni la fatiga
        de aplicación. Actualiza sensores de sueño sin borrar el contexto desktop.
        Devuelve el mismo formato de evaluación (`phase`, `inactivity_hours`,
        `sleep_probability`, `timer_paused` y `events`).
        """

        if not isinstance(payload, MobileTelemetryPayload):
            payload = MobileTelemetryPayload.model_validate(payload)
        async with self._lock:
            now = self._monotonic_now(self._clock())
            # Integrar con la muestra anterior ANTES de sustituir los sensores.
            self._advance_timer_locked(now)
            self.received_at = now
            self._sensor_received_at = now
            self._sensor_charging, self._sensor_heart_rate = payload.is_charging, payload.heart_rate
            parsed_location = _parse_mobile_location(payload.gps_location)
            state: dict[str, Any] = {
                "battery_level": payload.battery_level,
                "is_charging": payload.is_charging,
                "heart_rate": payload.heart_rate,
                "gps_location": payload.gps_location,
            }
            if isinstance(parsed_location, tuple):
                state["coordinates"] = {
                    "latitude": parsed_location[0],
                    "longitude": parsed_location[1],
                }
            else:
                state["location_label"] = parsed_location
                self._remember_mobile_label(parsed_location)
            state["location_context"] = self._mobile_context.value
            self.latest_mobile_state = state

            mobile_events = self._mobile_events_locked(payload, parsed_location, now)
            evaluation = self._evaluate_locked(now)
            if mobile_events:
                evaluation["events"] = mobile_events + evaluation["events"]
            return evaluation

    async def evaluate(self, now: datetime | None = None) -> dict[str, Any]:
        """Evaluar sin esperar un nuevo webhook ni usar red."""

        async with self._lock:
            return self._evaluate_locked(self._monotonic_now(self._clock() if now is None else now))

    def _mobile_events_locked(
        self,
        payload: MobileTelemetryPayload,
        parsed_location: tuple[float, float] | str,
        now: datetime,
    ) -> list[dict[str, Any]]:
        """Generar advertencias móviles locales bajo el lock del motor."""

        events: list[dict[str, Any]] = []
        if payload.is_charging or payload.battery_level >= 15:
            self._mobile_low_battery_alerted = False
        elif not self._mobile_low_battery_alerted:
            events.append(
                {
                    "phase": 0,
                    "kind": "low_battery",
                    "text": (
                        f"Batería baja: queda un {payload.battery_level}% "
                        "y el dispositivo no está cargando."
                    ),
                    "requires_voice": False,
                    "critical": False,
                }
            )
            self._mobile_low_battery_alerted = True

        if isinstance(parsed_location, tuple):
            previous = self._mobile_previous_coordinates
            previous_at = self._mobile_previous_coordinate_at
            self._mobile_previous_coordinates = parsed_location
            self._mobile_previous_coordinate_at = now
            if previous is None or previous_at is None:
                return events
            elapsed = (now - previous_at).total_seconds()
            if elapsed <= 0 or elapsed > self.gps_jump_window_seconds:
                return events
            distance = self._haversine_km(previous, parsed_location)
            if distance < self.gps_jump_km:
                return events
            last_alert = self._mobile_last_location_alert_at
            if last_alert is not None:
                since_alert = (now - last_alert).total_seconds()
                if since_alert < self._GPS_ALERT_COOLDOWN_SECONDS:
                    return events
            self._mobile_last_location_alert_at = now
            events.append(
                {
                    "phase": 0,
                    "kind": "location_jump",
                    "text": (
                        f"Cambio de ubicación detectado: {distance:.2f} km "
                        f"en {elapsed:.0f} s."
                    ),
                    "requires_voice": False,
                    "critical": False,
                }
            )
        return events

    def _remember_mobile_label(self, label: str) -> None:
        """Conservar sólo etiquetas de contexto conocidas, nunca una geocerca."""

        normalized = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode().casefold()
        compact = normalized.replace("_", " ").replace("-", " ")
        words = set(compact.split())
        if normalized in _UNKNOWN_LOCATION_LABELS:
            return
        if "ipn" in words or normalized == "ipn":
            self._mobile_context = Location.IPN
        elif words & {"deporte", "deportes", "sports", "sport"}:
            self._mobile_context = Location.SPORTS

    @staticmethod
    def _haversine_km(first: tuple[float, float], second: tuple[float, float]) -> float:
        """Calcular distancia superficial entre dos coordenadas válidas."""

        radius_km = 6371.0088
        latitude_1, longitude_1 = map(math.radians, first)
        latitude_2, longitude_2 = map(math.radians, second)
        delta_latitude = latitude_2 - latitude_1
        delta_longitude = longitude_2 - longitude_1
        a = (
            math.sin(delta_latitude / 2) ** 2
            + math.cos(latitude_1)
            * math.cos(latitude_2)
            * math.sin(delta_longitude / 2) ** 2
        )
        return radius_km * 2 * math.asin(math.sqrt(min(1.0, a)))

    def _sleep_conditions(self) -> bool:
        payload = self._last_payload
        return bool(
            not (payload and payload.activity)
            and self._sensor_charging
            and self._sensor_heart_rate is not None
            and self._sensor_heart_rate < self.low_heart_rate
        )

    def _sleep_probability_at(self, now: datetime) -> float:
        if self._sensor_received_at is None or not self._sleep_conditions():
            return 0.0
        if now - self._sensor_received_at > self.sleep_telemetry_max_age or not 0 <= now.hour < 6:
            return 0.0
        return self._SLEEP_PROBABILITY

    def _sleep_seconds_between(self, start: datetime, end: datetime) -> float:
        """Sumar sólo el solapamiento nocturno de una muestra no caducada."""

        if self._sensor_received_at is None or not self._sleep_conditions():
            return 0.0
        start = max(start, self._sensor_received_at)
        end = min(end, self._sensor_received_at + self.sleep_telemetry_max_age)
        if end <= start:
            return 0.0
        day, result = start.date(), 0.0
        while day <= end.date():
            midnight = datetime.combine(day, time(0), tzinfo=self._timezone)
            six = datetime.combine(day, time(6), tzinfo=self._timezone)
            lower, upper = max(start, midnight), min(end, six)
            if upper > lower:
                result += (upper - lower).total_seconds()
            day += timedelta(days=1)
        return result

    def _advance_timer_locked(self, now: datetime) -> None:
        elapsed = max(0.0, (now - self._last_evaluated_at).total_seconds())
        self._effective_inactivity_seconds += max(
            0.0,
            elapsed - self._sleep_seconds_between(self._last_evaluated_at, now),
        )
        self._last_evaluated_at = now

    def _evaluate_locked(self, now: datetime) -> dict[str, Any]:
        self._advance_timer_locked(now)
        sleep_probability = self._sleep_probability_at(now)
        hours = self._effective_inactivity_seconds / 3600.0
        first_threshold = (
            4.0
            if self._last_payload and self._last_payload.location in {Location.IPN, Location.SPORTS}
            else 2.0
        )
        phase = 3 if hours >= 12.0 else 2 if hours >= 5.0 else 1 if hours >= first_threshold else 0
        events: list[dict[str, Any]] = []
        if self._pending_fatigue_event:
            events.append(
                {
                    "phase": 0,
                    "kind": "mental_fatigue",
                    "text": self._FATIGUE_TEXT,
                    "requires_voice": True,
                    "critical": False,
                }
            )
            self._pending_fatigue_event = False
        for next_phase in range(1, phase + 1):
            if next_phase not in self._emitted_phases:
                events.append(self._phase_event(next_phase))
                self._emitted_phases.add(next_phase)
        return {
            "phase": phase,
            "inactivity_hours": hours,
            "sleep_probability": sleep_probability,
            "timer_paused": sleep_probability > 0,
            "events": events,
        }

    @staticmethod
    def _phase_event(phase: int) -> dict[str, Any]:
        texts = {
            1: "¿Te compilaron en modo estatua, choom? Muévete un poco.",
            2: "Cinco horas de inactividad. Muévete ahora; esto ya requiere atención.",
            3: "Doce horas o más de inactividad. Esto es crítico: revisa tu estado.",
        }
        return {
            "phase": phase,
            "kind": "inactivity",
            "text": texts[phase],
            "requires_voice": phase == 2,
            "critical": phase == 3,
        }

    def _update_mental_fatigue(self, payload: TelemetryPayload) -> None:
        app = payload.active_app.strip().casefold() if payload.active_app else ""
        if app != self._mental_app or payload.active_app_hours == 0:
            self._mental_fatigue_emitted = False
        self._mental_app = app
        if (
            ("code::blocks" in app or "pdf" in app)
            and payload.active_app_hours > 3
            and not self._mental_fatigue_emitted
        ):
            self._mental_fatigue_emitted = True
            self._pending_fatigue_event = True

    def _monotonic_now(self, value: datetime) -> datetime:
        normalized = self._coerce_datetime(value)
        self._last_observed_at = max(normalized, self._last_observed_at)
        return self._last_observed_at

    def _coerce_datetime(self, value: datetime) -> datetime:
        return value.replace(tzinfo=self._timezone) if value.tzinfo is None else value.astimezone(self._timezone)


__all__ = ["FuzzyEngine", "Location", "MobileTelemetryPayload", "TelemetryPayload"]
