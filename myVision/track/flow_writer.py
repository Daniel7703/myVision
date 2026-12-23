"""Persist and broadcast crossing counts produced by flow counters."""

import datetime
import hashlib
import logging
import queue
import threading
import time
from typing import Any

from peewee import fn

from myVision.comms.mqtt import MqttClient
from myVision.models import FlowCount
from myVision.track.flow_counter import FlowCrossing

logger = logging.getLogger(__name__)

FlowKey = tuple[str, str, str, str, datetime.datetime]


def bucket_start_for(frame_time: float) -> datetime.datetime:
    """Return the naive UTC hour bucket that contains the given timestamp."""
    moment = datetime.datetime.fromtimestamp(frame_time, tz=datetime.UTC)
    return moment.replace(minute=0, second=0, microsecond=0, tzinfo=None)


def flow_count_id(key: FlowKey) -> str:
    """Build a stable id for one aggregate row."""
    camera, line, direction, label, bucket = key
    raw = f"{camera}|{line}|{direction}|{label}|{bucket.isoformat()}".encode()
    return hashlib.blake2s(raw, digest_size=12).hexdigest()


class FlowCountWriter(threading.Thread):
    """Accumulate crossings in memory and upsert hourly aggregates."""

    def __init__(
        self,
        flow_queue: Any,
        stop_event: Any,
        dispatcher: Any,
        flush_interval: float = 1.0,
    ) -> None:
        super().__init__(name="flow_count_writer", daemon=True)
        self.flow_queue = flow_queue
        self.stop_event = stop_event
        self.dispatcher = dispatcher
        self.flush_interval = flush_interval
        self.pending: dict[FlowKey, int] = {}
        self.mqtt = next(
            (
                comm
                for comm in getattr(dispatcher, "comms", [])
                if isinstance(comm, MqttClient)
            ),
            None,
        )

    def run(self) -> None:
        last_flush = time.monotonic()

        while not self.stop_event.is_set():
            try:
                crossing = self.flow_queue.get(timeout=0.5)
            except queue.Empty:
                pass
            else:
                self._accumulate(crossing)

            if time.monotonic() - last_flush >= self.flush_interval:
                self._flush()
                last_flush = time.monotonic()

        # Drain whatever the tracked object processor queued before it exited.
        while True:
            try:
                crossing = self.flow_queue.get_nowait()
            except queue.Empty:
                break
            else:
                self._accumulate(crossing)

        self._flush()

    def _accumulate(self, crossing: FlowCrossing) -> None:
        key: FlowKey = (
            crossing.camera,
            crossing.line,
            crossing.direction,
            crossing.label,
            bucket_start_for(crossing.frame_time),
        )
        self.pending[key] = self.pending.get(key, 0) + 1

    def _flush(self) -> None:
        if not self.pending:
            return

        batch = self.pending
        self.pending = {}
        updates: list[dict[str, Any]] = []

        try:
            for key, increment in batch.items():
                camera, line, direction, label, bucket = key
                FlowCount.insert(
                    id=flow_count_id(key),
                    camera=camera,
                    line=line,
                    direction=direction,
                    label=label,
                    bucket_start=bucket,
                    count=increment,
                ).on_conflict(
                    conflict_target=(
                        FlowCount.camera,
                        FlowCount.line,
                        FlowCount.direction,
                        FlowCount.label,
                        FlowCount.bucket_start,
                    ),
                    update={
                        FlowCount.count: FlowCount.count + increment,
                    },
                ).execute()

                total = (
                    FlowCount.select(fn.SUM(FlowCount.count))
                    .where(
                        (FlowCount.camera == camera)
                        & (FlowCount.line == line)
                        & (FlowCount.direction == direction)
                        & (FlowCount.label == label)
                    )
                    .scalar()
                )

                updates.append(
                    {
                        "camera": camera,
                        "line": line,
                        "direction": direction,
                        "label": label,
                        "bucket_start": bucket.replace(tzinfo=datetime.UTC).isoformat(),
                        "count": increment,
                        "total": int(total or 0),
                        "timestamp": time.time(),
                    }
                )
        except Exception:
            logger.exception("Failed to write flow counts")
            # Put the increments back so the next flush can retry them.
            for key, increment in batch.items():
                self.pending[key] = self.pending.get(key, 0) + increment
            return

        for update in updates:
            self._broadcast(update)

    def _broadcast(self, update: dict[str, Any]) -> None:
        try:
            self.dispatcher.publish("flow_counting", update, False)
        except Exception:
            logger.exception("Failed to publish flow count to websocket")

        if self.mqtt is None:
            return

        try:
            self.mqtt.publish(
                f"{update['camera']}/flow/{update['line']}/{update['direction']}",
                update["total"],
                True,
            )
        except Exception:
            logger.exception("Failed to publish flow count to MQTT")
