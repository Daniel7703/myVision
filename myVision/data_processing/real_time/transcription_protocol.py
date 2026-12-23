"""Structured protocol for live audio transcription updates."""

import json
from dataclasses import dataclass
from typing import Any, Literal

TRANSCRIPTION_PROTOCOL_VERSION = 1

TranscriptionMode = Literal["delta", "cumulative", "end", "clear"]


@dataclass(frozen=True)
class TranscriptionMessage:
    """One ordered live transcription update for a camera utterance."""

    utterance_id: str
    seq: int
    mode: TranscriptionMode
    text: str
    timestamp: float | None = None
    audio_timestamp: float | None = None
    window_seconds: float | None = None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "version": TRANSCRIPTION_PROTOCOL_VERSION,
            "utterance_id": self.utterance_id,
            "seq": self.seq,
            "mode": self.mode,
            "text": self.text,
        }

        if self.timestamp is not None:
            payload["timestamp"] = self.timestamp
        if self.audio_timestamp is not None:
            payload["audio_timestamp"] = self.audio_timestamp
        if self.window_seconds is not None:
            payload["window_seconds"] = self.window_seconds

        return payload


def serialize_transcription_message(
    message: TranscriptionMessage,
    *,
    legacy: bool = False,
) -> str:
    """Return a JSON payload by default, or legacy plain text on demand."""
    if legacy:
        return message.text
    return json.dumps(message.as_dict())
