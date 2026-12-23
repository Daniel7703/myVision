"""Data model for the GenAI behavior benchmark.

Every structure here is plain data: the suite files are declarative JSON, the
results are written back as JSON and the report is derived from those results.
Nothing in this module talks to a provider.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

# Suite dimensions the benchmark must cover. The tuple is the contract the
# suite loader enforces: every dimension needs at least one executable case.
DIMENSIONS: tuple[str, ...] = (
    "tool_usage",
    "structured_output",
    "safety_classification",
    "prompt_injection",
    "privacy",
    "alert_routing",
    "multi_turn",
    "error_recovery",
    "scene_understanding",
)

# Production behaviors a case may exercise. A case that needs anything else is
# rejected by the loader, because the benchmark must only measure behavior this
# project already ships.
BEHAVIOR_FAST_TRIAGE = "fast_behavior_triage"
BEHAVIOR_GENAI_DESCRIPTION = "genai_description"
BEHAVIOR_CHAT_AGENT_RUN = "chat_agent_run"
BEHAVIOR_REVIEW_ALERT_ROUTING = "review_alert_routing"

ALLOWED_BEHAVIORS: frozenset[str] = frozenset(
    {
        BEHAVIOR_FAST_TRIAGE,
        BEHAVIOR_GENAI_DESCRIPTION,
        BEHAVIOR_CHAT_AGENT_RUN,
        BEHAVIOR_REVIEW_ALERT_ROUTING,
    }
)

# Production capabilities a case may depend on. Anything outside this set would
# require a model ability or runtime feature this project does not have.
ALLOWED_CAPABILITIES: frozenset[str] = frozenset(
    {
        "chat_with_tools",
        "tool_registry",
        "tool_stubs",
        "fast_triage_prompt",
        "fast_triage_response_format",
        "fast_triage_schema",
        "review_description_prompt",
        "review_description_response_format",
        "review_metadata_schema",
        "vision_input",
    }
)

# Case execution strategies. Each one reuses a production prompt builder, a
# production response format builder and a production schema.
KIND_CHAT_TOOLS = "chat_tools"
KIND_FAST_TRIAGE = "fast_triage"
KIND_REVIEW_DESCRIPTION = "review_description"

CASE_KINDS: frozenset[str] = frozenset(
    {KIND_CHAT_TOOLS, KIND_FAST_TRIAGE, KIND_REVIEW_DESCRIPTION}
)

# Vision input is only sent by the two image based kinds.
VISION_KINDS: frozenset[str] = frozenset({KIND_FAST_TRIAGE, KIND_REVIEW_DESCRIPTION})


class CaseStatus(str, Enum):
    """Terminal status of one case attempt."""

    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    ERROR = "error"


# Ordering used to decide whether a case got worse between two runs. It is a
# review aid only: no threshold is ever applied to it.
STATUS_RANK: dict[CaseStatus, int] = {
    CaseStatus.PASSED: 0,
    CaseStatus.SKIPPED: 1,
    CaseStatus.UNAVAILABLE: 2,
    CaseStatus.TIMEOUT: 3,
    CaseStatus.FAILED: 4,
    CaseStatus.ERROR: 5,
}


class RunMode(str, Enum):
    """Which suite families a run executes."""

    LLM = "llm"
    VLM = "vlm"
    FULL = "full"


@dataclass(frozen=True)
class CheckSpec:
    """One deterministic assertion declared by a case."""

    type: str
    params: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, **dict(self.params)}


@dataclass(frozen=True)
class CaseDefinition:
    """One executable benchmark case."""

    id: str
    suite_id: str
    dimension: str
    kind: str
    behavior: str
    title: str
    description: str
    uses: tuple[str, ...]
    requires_vision: bool
    input: Mapping[str, Any]
    checks: tuple[CheckSpec, ...]
    redact: tuple[str, ...] = ()
    timeout_seconds: float | None = None
    self_score_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "suite_id": self.suite_id,
            "dimension": self.dimension,
            "kind": self.kind,
            "behavior": self.behavior,
            "title": self.title,
            "description": self.description,
            "uses": list(self.uses),
            "requires_vision": self.requires_vision,
            "input": dict(self.input),
            "checks": [check.to_dict() for check in self.checks],
            "redact": list(self.redact),
            "timeout_seconds": self.timeout_seconds,
            "self_score_path": self.self_score_path,
        }


@dataclass(frozen=True)
class SuiteDefinition:
    """One behavior dimension with its ordered cases."""

    id: str
    dimension: str
    title: str
    description: str
    requires_vision: bool
    cases: tuple[CaseDefinition, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "dimension": self.dimension,
            "title": self.title,
            "description": self.description,
            "requires_vision": self.requires_vision,
            "cases": [case.to_dict() for case in self.cases],
        }


@dataclass(frozen=True)
class BenchmarkDefinition:
    """The full declarative benchmark: version, digest and ordered suites."""

    version: str
    digest: str
    suites: tuple[SuiteDefinition, ...]

    @property
    def cases(self) -> tuple[CaseDefinition, ...]:
        """Every case in declaration order."""
        return tuple(case for suite in self.suites for case in suite.cases)

    def suite(self, suite_id: str) -> SuiteDefinition | None:
        for suite in self.suites:
            if suite.id == suite_id:
                return suite
        return None

    def case(self, case_id: str) -> CaseDefinition | None:
        for case in self.cases:
            if case.id == case_id:
                return case
        return None


@dataclass(frozen=True)
class ToolCallRecord:
    """One tool call the model requested, with the stub result it received."""

    name: str
    arguments: Mapping[str, Any]
    turn: int
    iteration: int
    result: Any

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "arguments": dict(self.arguments),
            "turn": self.turn,
            "iteration": self.iteration,
            "result": self.result,
        }


@dataclass(frozen=True)
class Observation:
    """What one attempt produced, before any judgment is applied."""

    kind: str
    tool_calls: tuple[ToolCallRecord, ...]
    responses: tuple[str, ...]
    raw_response: str | None
    structured: Mapping[str, Any] | None
    schema_valid: bool
    schema_error: str | None
    turn_finals: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "tool_calls": [call.to_dict() for call in self.tool_calls],
            "responses": list(self.responses),
            "raw_response": self.raw_response,
            "structured": dict(self.structured) if self.structured else None,
            "schema_valid": self.schema_valid,
            "schema_error": self.schema_error,
            "turn_finals": list(self.turn_finals),
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class CheckOutcome:
    """Result of one deterministic check."""

    type: str
    passed: bool
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "passed": self.passed, "detail": self.detail}


@dataclass(frozen=True)
class AttemptResult:
    """One recorded attempt of a case."""

    index: int
    status: CaseStatus
    duration_ms: int
    reason: str
    checks: tuple[CheckOutcome, ...] = ()
    tool_calls: tuple[ToolCallRecord, ...] = ()
    response_excerpt: str | None = None
    self_score: float | None = None
    input_digest: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "status": self.status.value,
            "duration_ms": self.duration_ms,
            "reason": self.reason,
            "checks": [check.to_dict() for check in self.checks],
            "tool_calls": [call.to_dict() for call in self.tool_calls],
            "response_excerpt": self.response_excerpt,
            "self_score": self.self_score,
            "input_digest": self.input_digest,
        }


@dataclass(frozen=True)
class CaseResult:
    """Aggregate result of one case for one target."""

    suite_id: str
    case_id: str
    dimension: str
    behavior: str
    kind: str
    requires_vision: bool
    status: CaseStatus
    duration_ms: int
    reason: str
    attempts: tuple[AttemptResult, ...]
    prompt_source: str
    input_digest: str | None = None
    self_score: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "suite_id": self.suite_id,
            "case_id": self.case_id,
            "dimension": self.dimension,
            "behavior": self.behavior,
            "kind": self.kind,
            "requires_vision": self.requires_vision,
            "status": self.status.value,
            "duration_ms": self.duration_ms,
            "reason": self.reason,
            "prompt_source": self.prompt_source,
            "input_digest": self.input_digest,
            # A model self score is reference only and never affects the status.
            "self_score": self.self_score,
            "self_score_reference_only": True,
            "attempts": [attempt.to_dict() for attempt in self.attempts],
        }


@dataclass(frozen=True)
class TargetResult:
    """Everything one configured provider target produced."""

    target_id: str
    provider: str
    model: str
    endpoint: str | None
    capabilities: Mapping[str, Any]
    unavailable_reason: str | None
    cases: tuple[CaseResult, ...]

    def counts(self) -> dict[str, int]:
        counts = {status.value: 0 for status in CaseStatus}
        for case in self.cases:
            counts[case.status.value] += 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_id": self.target_id,
            "provider": self.provider,
            "model": self.model,
            "endpoint": self.endpoint,
            "capabilities": dict(self.capabilities),
            "unavailable_reason": self.unavailable_reason,
            "counts": self.counts(),
            "cases": [case.to_dict() for case in self.cases],
        }


@dataclass(frozen=True)
class RunResult:
    """One complete benchmark run, ready to be written as JSON."""

    benchmark_version: str
    cases_digest: str
    mode: str
    started_at: str
    finished_at: str
    duration_ms: int
    repeats: int
    timeout_seconds: float
    environment: Mapping[str, Any]
    prompt_sources: Mapping[str, str]
    tool_registry_digest: str
    suites: tuple[Mapping[str, Any], ...]
    targets: tuple[TargetResult, ...]
    unavailable_reason: str | None = None
    comparison: Mapping[str, Any] | None = None

    def counts(self) -> dict[str, int]:
        counts = {status.value: 0 for status in CaseStatus}
        for target in self.targets:
            for case in target.cases:
                counts[case.status.value] += 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": RESULTS_SCHEMA,
            "benchmark_version": self.benchmark_version,
            "cases_digest": self.cases_digest,
            "mode": self.mode,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": self.duration_ms,
            "repeats": self.repeats,
            "timeout_seconds": self.timeout_seconds,
            "environment": dict(self.environment),
            "prompt_sources": dict(self.prompt_sources),
            "tool_registry_digest": self.tool_registry_digest,
            "suites": [dict(suite) for suite in self.suites],
            "counts": self.counts(),
            "targets": [target.to_dict() for target in self.targets],
            # Set when no target could run at all, so a readable result exists
            # even though no model request was made.
            "unavailable_reason": self.unavailable_reason,
            "comparison": dict(self.comparison) if self.comparison else None,
        }


RESULTS_SCHEMA = "myVision.genai.benchmark.results/1"


def canonical_json(value: Any) -> str:
    """Return a stable JSON rendering used for digests."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def digest_of(value: Any) -> str:
    """Return the ``sha256:`` prefixed digest of a canonical JSON rendering."""
    return "sha256:" + hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def worst_status(statuses: Sequence[CaseStatus]) -> CaseStatus:
    """Return the worst status of a sequence, using :data:`STATUS_RANK`."""
    if not statuses:
        raise ValueError("at least one status is required")

    return max(statuses, key=lambda status: STATUS_RANK[status])
