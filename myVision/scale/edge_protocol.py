"""Protocol messages for edge outbox backfill and status reporting."""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from myVision.scale.ingest import IdempotentBatchIngestor, IngestError
from myVision.scale.outbox import OutboxRecord

INGEST_BATCH_MESSAGE = "ingest_batch"
INGEST_ACK_MESSAGE = "ingest_ack"
STATUS_SUMMARY_MESSAGE = "status_summary"
STATUS_ACK_MESSAGE = "status_ack"


class EdgeProtocolError(RuntimeError):
    """Base error for edge control-plane application messages."""


class InvalidEdgeProtocolError(EdgeProtocolError, ValueError):
    """Raised when an edge protocol message is malformed."""


@dataclass(frozen=True, slots=True)
class ReceivedStatusSummary:
    """Latest status summary received from an edge node."""

    node_id: str
    summary: dict[str, Any]
    received_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "summary": copy.deepcopy(self.summary),
            "received_at": self.received_at,
        }


def _timestamp(clock: Callable[[], float]) -> float:
    value = clock()
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidEdgeProtocolError("clock must return a number")
    return float(value)


def _require_node_id(node_id: object) -> str:
    if not isinstance(node_id, str) or not node_id or node_id != node_id.strip():
        raise InvalidEdgeProtocolError("node_id must be a non-empty token")
    return node_id


def build_ingest_batch_message(
    node_id: str,
    batch_id: str,
    records: Sequence[OutboxRecord],
    *,
    sent_at: float | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Build an ingest batch message from pending outbox records."""
    resolved_node = _require_node_id(node_id)
    if not isinstance(batch_id, str) or not batch_id.strip():
        raise InvalidEdgeProtocolError("batch_id must not be empty")
    if not records:
        raise InvalidEdgeProtocolError("records must not be empty")
    items: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, OutboxRecord):
            raise InvalidEdgeProtocolError("records must contain OutboxRecord items")
        items.append(
            {
                "item_id": record.item_id,
                "idempotency_key": record.idempotency_key,
                "kind": record.kind,
                "payload": copy.deepcopy(record.payload),
                "sequence": record.sequence,
                "node_id": resolved_node,
            }
        )
    timestamp = _timestamp(clock) if sent_at is None else sent_at
    return {
        "type": INGEST_BATCH_MESSAGE,
        "node_id": resolved_node,
        "batch_id": batch_id,
        "items": items,
        "sent_at": timestamp,
    }


def build_status_summary_message(
    node_id: str,
    summary: Mapping[str, Any],
    *,
    sent_at: float | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Wrap an edge status summary in a protocol message."""
    resolved_node = _require_node_id(node_id)
    if not isinstance(summary, Mapping):
        raise InvalidEdgeProtocolError("summary must be a mapping")
    timestamp = _timestamp(clock) if sent_at is None else sent_at
    return {
        "type": STATUS_SUMMARY_MESSAGE,
        "node_id": resolved_node,
        "summary": copy.deepcopy(dict(summary)),
        "sent_at": timestamp,
    }


class EdgeControlPlaneReceiver:
    """Handles edge application messages and produces acknowledgements."""

    def __init__(
        self,
        ingestor: IdempotentBatchIngestor,
        *,
        clock: Callable[[], float] = time.time,
        max_status_history: int = 256,
    ) -> None:
        if not isinstance(ingestor, IdempotentBatchIngestor):
            raise InvalidEdgeProtocolError(
                "ingestor must be an IdempotentBatchIngestor"
            )
        if not callable(clock):
            raise InvalidEdgeProtocolError("clock must be callable")
        if (
            isinstance(max_status_history, bool)
            or not isinstance(max_status_history, int)
            or max_status_history < 1
        ):
            raise InvalidEdgeProtocolError("max_status_history must be at least 1")
        self._ingestor = ingestor
        self._clock = clock
        self._max_status_history = max_status_history
        self._lock = threading.RLock()
        self._latest_status: dict[str, ReceivedStatusSummary] = {}
        self._status_history: list[ReceivedStatusSummary] = []
        self._batches_received = 0
        self._summaries_received = 0

    @property
    def ingestor(self) -> IdempotentBatchIngestor:
        return self._ingestor

    def handle_message(
        self,
        node_id: str,
        message: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        """Process one message and return a response message when required."""
        resolved_node = _require_node_id(node_id)
        if not isinstance(message, Mapping):
            raise InvalidEdgeProtocolError("message must be a mapping")
        message_node = message.get("node_id")
        if message_node is not None and message_node != resolved_node:
            raise InvalidEdgeProtocolError(
                "message node_id does not match the connected node"
            )
        message_type = message.get("type")
        if message_type == INGEST_BATCH_MESSAGE:
            return self._handle_ingest_batch(resolved_node, message)
        if message_type == STATUS_SUMMARY_MESSAGE:
            return self._handle_status_summary(resolved_node, message)
        return None

    def latest_status(self, node_id: str) -> ReceivedStatusSummary | None:
        resolved_node = _require_node_id(node_id)
        with self._lock:
            status = self._latest_status.get(resolved_node)
            return (
                None
                if status is None
                else ReceivedStatusSummary(
                    node_id=status.node_id,
                    summary=copy.deepcopy(status.summary),
                    received_at=status.received_at,
                )
            )

    def list_status_summaries(
        self, *, node_id: str | None = None
    ) -> list[ReceivedStatusSummary]:
        if node_id is not None:
            resolved = _require_node_id(node_id)
        with self._lock:
            history = [
                ReceivedStatusSummary(
                    node_id=entry.node_id,
                    summary=copy.deepcopy(entry.summary),
                    received_at=entry.received_at,
                )
                for entry in self._status_history
                if node_id is None or entry.node_id == resolved
            ]
            return history

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "batches_received": self._batches_received,
                "summaries_received": self._summaries_received,
                "nodes_reporting": len(self._latest_status),
            }

    def _handle_ingest_batch(
        self, node_id: str, message: Mapping[str, Any]
    ) -> dict[str, Any]:
        batch_id = message.get("batch_id")
        if not isinstance(batch_id, str) or not batch_id.strip():
            raise InvalidEdgeProtocolError("batch_id must be a non-empty string")
        items = message.get("items")
        if not isinstance(items, list) or not items:
            raise InvalidEdgeProtocolError(
                "ingest_batch requires a non-empty items list"
            )
        try:
            result = self._ingestor.ingest_batch(
                node_id,
                items,
                batch_id=batch_id,
            )
        except IngestError as err:
            raise InvalidEdgeProtocolError(str(err)) from err
        with self._lock:
            self._batches_received += 1
        payload = result.to_dict()
        return {
            "type": INGEST_ACK_MESSAGE,
            **payload,
        }

    def _handle_status_summary(
        self, node_id: str, message: Mapping[str, Any]
    ) -> dict[str, Any]:
        summary = message.get("summary")
        if not isinstance(summary, Mapping):
            raise InvalidEdgeProtocolError("status_summary requires a summary mapping")
        received_at = _timestamp(self._clock)
        entry = ReceivedStatusSummary(
            node_id=node_id,
            summary=copy.deepcopy(dict(summary)),
            received_at=received_at,
        )
        with self._lock:
            self._latest_status[node_id] = entry
            self._status_history.append(entry)
            if len(self._status_history) > self._max_status_history:
                del self._status_history[:1]
            self._summaries_received += 1
            summary_count = self._summaries_received
        return {
            "type": STATUS_ACK_MESSAGE,
            "node_id": node_id,
            "received_at": received_at,
            "summary_count": summary_count,
        }
