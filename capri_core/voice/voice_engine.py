"""Metadatos acústicos del servidor; ElevenLabs y reproducción viven en el cliente."""
from __future__ import annotations

import re
from typing import Any, TypedDict


_TAG_PATTERN = re.compile(
    r"<(?P<tag>voice_note|humming)>(?P<content>.*?)</(?P=tag)>",
    flags=re.DOTALL,
)


class VoiceSegment(TypedDict):
    """Segmento de voz que habría sido enviado a un motor externo."""

    type: str
    text: str
    simulated: bool


class VoiceProcessResult(TypedDict):
    """Respuesta del procesamiento local de voz."""

    simulated: bool
    segments: list[VoiceSegment]


class VoiceEngine:
    """Preparar instrucciones de voz sin sintetizar dos veces ni usar red externa."""

    def __init__(self, enabled: bool = False, api_key: str = "") -> None:
        """Mantener compatibilidad de configuración; la clave real solo la necesita el cliente."""
        self.enabled = bool(enabled)
        # No conservar una credencial que este proceso nunca debe enviar.
        del api_key

    async def process(self, text: str, force: bool = False) -> dict[str, Any]:
        """Extraer etiquetas; simulated indica únicamente que el servidor no produce audio."""
        if not isinstance(text, str):
            raise TypeError("text debe ser texto")

        segments: list[VoiceSegment] = []
        for match in _TAG_PATTERN.finditer(text):
            content = match.group("content").strip()
            if content:
                segments.append(
                    {
                        "type": match.group("tag"),
                        "text": content,
                        "simulated": True,
                    }
                )

        if force and not segments and text.strip():
            segments.append(
                {
                    "type": "voice_note",
                    "text": text.strip(),
                    "simulated": True,
                }
            )

        return {"simulated": True, "renderer": "client", "segments": segments}


__all__ = ["VoiceEngine", "VoiceProcessResult", "VoiceSegment"]
