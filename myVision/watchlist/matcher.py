"""Match realtime recognition results against tracked targets."""

import datetime
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

from rapidfuzz.distance import Levenshtein

from myVision.config import FrigateConfig
from myVision.models import TrackedTarget, TrackedTargetHit

logger = logging.getLogger(__name__)

# Reload the target cache at most this often so enable/disable changes apply
# without restarting Frigate.
TARGET_CACHE_TTL = 5.0

# Forget an object after it has not been seen for this long, so the same
# object id can match again in a later appearance.
SEEN_TTL = 900.0


class TrackedTargetMatcher:
    """Compare tracked object updates with the configured watchlist."""

    def __init__(
        self,
        config: FrigateConfig,
        publish: Callable[[str, Any, bool], None],
        publish_detection: Callable[[dict[str, Any]], None],
    ) -> None:
        self.config = config
        self._publish = publish
        self._publish_detection = publish_detection
        self._lock = threading.Lock()
        self._targets: list[TrackedTarget] = []
        self._targets_loaded_at = 0.0
        self._seen: dict[tuple[str, str], float] = {}
        self._cooldowns: dict[tuple[str, str], float] = {}

    def invalidate(self) -> None:
        """Force the next update to reload targets from the database."""
        with self._lock:
            self._targets_loaded_at = 0.0

    def _get_targets(self) -> list[TrackedTarget]:
        now = time.monotonic()

        with self._lock:
            if now - self._targets_loaded_at < TARGET_CACHE_TTL:
                return self._targets

        try:
            targets = list(TrackedTarget.select().where(TrackedTarget.enabled == 1))
        except Exception:
            logger.exception("Failed to load tracked targets")
            return self._targets

        with self._lock:
            self._targets = targets
            self._targets_loaded_at = now
            enabled_ids = {target.id for target in targets}
            self._seen = {
                key: seen_at
                for key, seen_at in self._seen.items()
                if key[0] in enabled_ids
            }
            self._cooldowns = {
                key: hit_at
                for key, hit_at in self._cooldowns.items()
                if key[0] in enabled_ids
            }

        return targets

    def handle_tracked_object_update(self, payload: dict[str, Any]) -> None:
        """Match a recognition update, recording a hit per matching target."""
        if not isinstance(payload, dict):
            return  # type: ignore[unreachable]

        camera = payload.get("camera")
        object_id = payload.get("id")
        update_type = payload.get("type")

        if not camera or not object_id:
            return

        if update_type == "face":
            kind = "face"
            value = payload.get("name")
        elif update_type == "lpr":
            kind = "plate"
            value = payload.get("plate")
        else:
            return

        if not value:
            return

        for target in self._get_targets():
            if target.kind != kind:
                continue

            if target.cameras and camera not in target.cameras:
                continue

            if not self._matches(target, value):
                continue

            self._handle_hit(
                target,
                camera,
                object_id,
                value,
                payload.get("score"),
                payload.get("timestamp"),
            )

    def _matches(self, target: TrackedTarget, value: str) -> bool:
        if target.kind == "face":
            return target.face_name == value

        if not target.plate_pattern:
            return False

        if target.match_mode == "fuzzy":
            distance = target.match_distance

            if distance is None:
                distance = self.config.lpr.match_distance

            return Levenshtein.distance(target.plate_pattern, value) <= distance

        return target.plate_pattern == value

    def _handle_hit(
        self,
        target: TrackedTarget,
        camera: str,
        object_id: str,
        value: str,
        score: float | None,
        timestamp: float | None,
    ) -> None:
        now = time.monotonic()
        seen_key = (target.id, object_id)

        with self._lock:
            seen_at = self._seen.get(seen_key)

            if seen_at is not None and now - seen_at < SEEN_TTL:
                return

            self._seen[seen_key] = now

            cooldown_key = (target.id, camera)
            last_hit = self._cooldowns.get(cooldown_key)
            cooling_down = last_hit is not None and now - last_hit < max(
                target.cooldown, 0
            )

            if not cooling_down:
                self._cooldowns[cooldown_key] = now

        if timestamp is None:
            timestamp = time.time()

        event_timestamp = datetime.datetime.fromtimestamp(
            timestamp, tz=datetime.UTC
        ).replace(tzinfo=None)

        try:
            TrackedTargetHit.insert(
                id=uuid.uuid4().hex,
                target_id=target.id,
                camera=camera,
                event_id=object_id,
                object_id=object_id,
                kind=target.kind,
                value=value,
                score=score,
                snapshot_path=None,
                timestamp=event_timestamp,
            ).execute()
        except Exception:
            logger.exception("Failed to record tracked target hit for %s", target.id)

        hit = {
            "target_id": target.id,
            "target_name": target.name,
            "kind": target.kind,
            "camera": camera,
            "event_id": object_id,
            "object_id": object_id,
            "value": value,
            "score": score,
            "timestamp": timestamp,
        }

        logger.info(
            "Tracked target %s matched on %s (%s: %s)",
            target.name,
            camera,
            target.kind,
            value,
        )

        if target.notify and not cooling_down:
            try:
                self._publish("watchlist_hit", hit, False)
            except Exception:
                logger.exception("Failed to publish tracked target hit")

        try:
            self._publish_detection(hit)
        except Exception:
            logger.exception("Failed to publish tracked target detection")


def encode_hit(hit: dict[str, Any]) -> str:
    """Encode a hit payload for transports that expect JSON text."""
    return json.dumps(hit)
