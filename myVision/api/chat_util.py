"""Pure, stateless helpers used by the chat tool dispatchers.

These were extracted from myVision/api/chat.py to keep that module focused on
route handlers, tool dispatchers, and streaming loop internals. Nothing in
this file touches the FastAPI request, the embeddings context, or the chat
loop state — all inputs and outputs are plain data.
"""

import logging
import math
import time
from collections.abc import Generator
from datetime import datetime
from typing import Any

from myVision.embeddings.util import ZScoreNormalization
from myVision.models import Event
from myVision.scale.semantic_scoring import (
    DEFAULT_DESCRIPTION_WEIGHT,
    DEFAULT_VISUAL_WEIGHT,
    FusionWeights,
)

logger = logging.getLogger(__name__)


# Default similarity fusion weights for find_similar_objects. Runtime callers
# should pass configured FusionWeights so values are not hardcoded per call.
# Visual dominates because the feature's primary use case is "same specific object."
VISUAL_WEIGHT = DEFAULT_VISUAL_WEIGHT
DESCRIPTION_WEIGHT = DEFAULT_DESCRIPTION_WEIGHT


def chunk_content(content: str, chunk_size: int = 80) -> Generator[str, None, None]:
    """Yield content in word-aware chunks for streaming."""
    if not content:
        return
    words = content.split(" ")
    current: list[str] = []
    current_len = 0
    for w in words:
        current.append(w)
        current_len += len(w) + 1
        if current_len >= chunk_size:
            yield " ".join(current) + " "
            current = []
            current_len = 0
    if current:
        yield " ".join(current)


def format_local_time(timestamp: float) -> str:
    """Format a unix timestamp as the server-local string quoted to users."""
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %I:%M:%S %p")


def format_events_with_local_time(
    events_list: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Add human-readable local start/end times to each event for the LLM."""
    result = []
    for evt in events_list:
        if not isinstance(evt, dict):
            result.append(evt)
            continue
        copy_evt = dict(evt)
        try:
            start_ts = evt.get("start_time")
            end_ts = evt.get("end_time")
            if start_ts is not None:
                copy_evt["start_time_local"] = format_local_time(start_ts)
            if end_ts is not None:
                copy_evt["end_time_local"] = format_local_time(end_ts)
        except (TypeError, ValueError, OSError):
            pass
        result.append(copy_evt)
    return result


def distance_to_score(distance: float, stats: ZScoreNormalization) -> float:
    """Convert a cosine distance to a [0, 1] similarity score.

    Uses the existing ZScoreNormalization stats maintained by EmbeddingsContext
    to normalize across deployments, then a bounded sigmoid. Lower distance ->
    higher score. If stats are uninitialized (stddev == 0), returns a neutral
    0.5 so the fallback ordering by raw distance still dominates.
    """
    if stats.stddev == 0:
        return 0.5
    z = (distance - stats.mean) / stats.stddev
    # Sigmoid on -z so that small distance (good) -> high score.
    return 1.0 / (1.0 + math.exp(z))


def fuse_scores(
    visual_score: float | None,
    description_score: float | None,
    weights: FusionWeights | None = None,
) -> float | None:
    """Weighted fusion of visual and description similarity scores.

    If one side is missing (e.g., no description embedding for this event),
    the other side's score is returned alone with no penalty. If both are
    missing, returns None and the caller should drop the event.
    """
    if visual_score is None and description_score is None:
        return None
    if visual_score is None:
        return description_score
    if description_score is None:
        return visual_score
    active_weights = weights if weights is not None else FusionWeights()
    return (
        active_weights.visual_weight * visual_score
        + active_weights.description_weight * description_score
    )


def parse_iso_to_timestamp(value: str | None) -> float | None:
    """Parse an ISO-8601 string as server-local time -> unix timestamp.

    Mirrors the parsing _execute_search_objects uses so both tools accept the
    same format from the LLM.
    """
    if value is None:
        return None
    try:
        s = value.replace("Z", "").strip()[:19]
        dt = datetime.strptime(s, "%Y-%m-%dT%H:%M:%S")
        return time.mktime(dt.timetuple())
    except (ValueError, AttributeError, TypeError):
        logger.warning("Invalid timestamp format: %s", value)
        return None


def hydrate_event(
    event: Event,
    score: float | None = None,
    *,
    sources: list[str] | None = None,
    missing_modalities: list[str] | None = None,
    fusion_version: str | None = None,
) -> dict[str, Any]:
    """Convert an Event row into the dict shape returned by find_similar_objects."""
    data: dict[str, Any] = {
        "id": event.id,
        "camera": event.camera,
        "label": event.label,
        "sub_label": event.sub_label,
        "start_time": event.start_time,
        "end_time": event.end_time,
        "zones": event.zones,
    }
    if score is not None:
        data["score"] = score
    if sources is not None:
        data["sources"] = sources
    if missing_modalities is not None:
        data["missing_modalities"] = missing_modalities
    if fusion_version is not None:
        data["fusion_version"] = fusion_version
    return data
