"""Execute the benchmark deterministically against the selected targets.

Selection follows declaration order, every attempt is bounded by a timeout and
recorded, and nothing is retried implicitly. A case that cannot run still
produces a result and an event, so a run always reaches ``complete``.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import logging
import platform
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from myVision.chat_attachments.expansion import model_supports_vision
from myVision.data_processing.post.types import ReviewMetadata
from myVision.genai.benchmark.checkers import (
    CheckContext,
    evaluate_checks,
    resolve_path,
)
from myVision.genai.benchmark.config import TargetSpec
from myVision.genai.benchmark.events import EventStream
from myVision.genai.benchmark.models import (
    KIND_CHAT_TOOLS,
    KIND_FAST_TRIAGE,
    AttemptResult,
    BenchmarkDefinition,
    CaseDefinition,
    CaseResult,
    CaseStatus,
    CheckOutcome,
    Observation,
    RunMode,
    RunResult,
    SuiteDefinition,
    TargetResult,
    ToolCallRecord,
    digest_of,
    worst_status,
)
from myVision.genai.benchmark.prompts import (
    PROMPT_SOURCES,
    PreparedCase,
    PromptError,
    prepare_case,
)
from myVision.genai.benchmark.redaction import Redactor, sanitize_endpoint
from myVision.genai.benchmark.results import compare_results
from myVision.genai.benchmark.suites import SuiteError, registry_specs
from myVision.genai.benchmark.tools import (
    call_identifier,
    rejection_extra_messages,
    tool_registry_digest_payload,
)
from myVision.genai.types import FastTriageOutput
from myVision.genai.utils import build_assistant_message_for_conversation

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 120.0
MAX_EXCERPT_CHARS = 400
MAX_REPORTED_SCHEMA_ERRORS = 5

VISION_SOURCE_MODEL = "model_capabilities"
VISION_SOURCE_CLIENT = "client_property"
VISION_SOURCE_UNKNOWN = "unknown"

_CODE_FENCE_START = re.compile(r"^```[a-zA-Z0-9]*\n?")
_CODE_FENCE_END = re.compile(r"\n?```$")

ClientFactory = Callable[[TargetSpec], Any]
Finalize = Callable[[RunResult], Mapping[str, Any]]


@dataclass(frozen=True)
class RunOptions:
    """Everything the caller decides about a run."""

    mode: RunMode = RunMode.FULL
    repeats: int = 1
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    suites: tuple[str, ...] = ()
    cases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Capabilities:
    """What the provider reported about the selected model."""

    vision_supported: bool | None
    vision_source: str
    model_listed: bool | None
    model_count: int | None
    probe_error: str | None

    @classmethod
    def unknown(cls, reason: str | None = None) -> Capabilities:
        return cls(
            vision_supported=None,
            vision_source=VISION_SOURCE_UNKNOWN,
            model_listed=None,
            model_count=None,
            probe_error=reason,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "vision_supported": self.vision_supported,
            "vision_source": self.vision_source,
            "model_listed": self.model_listed,
            "model_count": self.model_count,
            "probe_error": self.probe_error,
        }


@dataclass(frozen=True)
class _Attempt:
    """What one attempt produced."""

    status: CaseStatus
    reason: str
    checks: tuple[CheckOutcome, ...] = ()
    tool_calls: tuple[ToolCallRecord, ...] = ()
    excerpt: str | None = None
    self_score: float | None = None


class _CachedCapabilities:
    """A client view whose capability listing was already fetched once.

    The production helper asks the client for its per-model capabilities, and
    the benchmark records which source decided the vision question. Without
    this view the provider would be queried twice for the same answer.
    """

    def __init__(self, client: Any, capabilities: Any) -> None:
        self._client = client
        self._capabilities = capabilities

    def list_model_capabilities(self) -> Any:
        return self._capabilities

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _strip_code_fence(response: str) -> str:
    """Remove a markdown code fence the way the production parsers do."""
    return _CODE_FENCE_END.sub("", _CODE_FENCE_START.sub("", response))


def _summarize_validation(err: ValidationError) -> str:
    """Summarize schema errors without echoing any input value."""
    parts: list[str] = []

    for detail in err.errors()[:MAX_REPORTED_SCHEMA_ERRORS]:
        location = ".".join(str(item) for item in detail.get("loc", ())) or "<root>"
        parts.append(f"{location}: {detail.get('msg', 'invalid value')}")

    remaining = len(err.errors()) - MAX_REPORTED_SCHEMA_ERRORS
    if remaining > 0:
        parts.append(f"and {remaining} more")

    return "; ".join(parts)


def _self_score(structured: Mapping[str, Any] | None, path: str | None) -> float | None:
    """Return the model self score for reference only, never for a judgment."""
    if not path or structured is None:
        return None

    value, found = resolve_path(structured, path)
    if not found or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None

    return float(value)


class BenchmarkRunner:
    """Run the declared benchmark against the selected targets."""

    def __init__(
        self,
        definition: BenchmarkDefinition,
        options: RunOptions,
        events: EventStream,
        *,
        redactor: Redactor | None = None,
        client_factory: ClientFactory,
        specs: Mapping[str, Any] | None = None,
        finalize: Finalize | None = None,
    ) -> None:
        """Create a runner.

        Args:
            definition: The loaded benchmark.
            options: What the caller decided about this run.
            events: Where progress events and human output go.
            redactor: Scrubber for credentials. A fresh one is used when omitted.
            client_factory: Builds the provider client of one target.
            specs: The real tool registry. Loaded from the registry when omitted.
            finalize: Called with the finished result before ``complete`` is
                emitted, to write artifacts. Its return value is merged into
                the ``complete`` event.
        """
        self._definition = definition
        self._options = options
        self._events = events
        self._redactor = redactor or Redactor()
        self._client_factory = client_factory
        self._specs = dict(specs) if specs is not None else registry_specs()
        self._finalize = finalize

    # ------------------------------------------------------------------
    # selection
    # ------------------------------------------------------------------

    def _suite_selection(self, suite: SuiteDefinition) -> tuple[bool, str | None]:
        if self._options.suites and suite.id not in self._options.suites:
            return False, f"suite {suite.id} was not selected for this run"

        if suite.requires_vision and self._options.mode is RunMode.LLM:
            return False, (
                f"mode {RunMode.LLM.value} runs language model suites only, "
                f"and {suite.id} needs vision input"
            )

        if not suite.requires_vision and self._options.mode is RunMode.VLM:
            return False, (
                f"mode {RunMode.VLM.value} runs vision suites only, "
                f"and {suite.id} is a language model suite"
            )

        return True, None

    def _case_selection(self, case: CaseDefinition) -> tuple[bool, str | None]:
        if self._options.cases and case.id not in self._options.cases:
            return False, f"case {case.id} was not selected for this run"

        return True, None

    def suite_summaries(self) -> tuple[dict[str, Any], ...]:
        """Return the per suite record stored in the results."""
        summaries: list[dict[str, Any]] = []

        for suite in self._definition.suites:
            selected, reason = self._suite_selection(suite)
            summaries.append(
                {
                    "id": suite.id,
                    "dimension": suite.dimension,
                    "title": suite.title,
                    "requires_vision": suite.requires_vision,
                    "selected": selected,
                    "skip_reason": reason,
                    "case_ids": [case.id for case in suite.cases],
                }
            )

        return tuple(summaries)

    # ------------------------------------------------------------------
    # bounded execution
    # ------------------------------------------------------------------

    def _run_bounded(self, work: Callable[[], Any], timeout: float) -> tuple[Any, bool]:
        """Run ``work`` in a daemon thread and give up after ``timeout`` seconds.

        A daemon thread is used on purpose: an attempt that hangs is abandoned
        instead of blocking the run, and it is never retried.

        Returns:
            The value of ``work``, or an :class:`_Attempt` describing the
            failure, plus whether the bound was exceeded.
        """
        box: dict[str, Any] = {}

        def target() -> None:
            try:
                box["value"] = work()
            except Exception as err:  # noqa: BLE001 - recorded as an attempt error
                box["error"] = err

        thread = threading.Thread(
            target=target, name="genai-benchmark-attempt", daemon=True
        )
        thread.start()
        thread.join(timeout)

        if thread.is_alive():
            return None, True

        error = box.get("error")
        if error is not None:
            return (
                _Attempt(
                    status=CaseStatus.ERROR,
                    reason=f"{type(error).__name__} while running the case",
                ),
                False,
            )

        return box.get("value"), False

    # ------------------------------------------------------------------
    # observation
    # ------------------------------------------------------------------

    def _observe_structured(
        self, client: Any, prepared: PreparedCase, timeout: float
    ) -> tuple[Observation, str | None]:
        response_format = (
            copy.deepcopy(dict(prepared.response_format))
            if prepared.response_format
            else None
        )
        raw = client._send(
            prepared.prompt,
            list(prepared.images),
            response_format,
            enable_thinking=prepared.enable_thinking,
            image_captions=(
                list(prepared.image_captions) if prepared.image_captions else None
            ),
            timeout=timeout,
            max_retries=0,
        )

        if not raw:
            return (
                Observation(
                    kind=prepared.kind,
                    tool_calls=(),
                    responses=(),
                    raw_response=None,
                    structured=None,
                    schema_valid=False,
                    schema_error=None,
                ),
                "the provider returned no response for this case",
            )

        text = str(raw)
        schema = (
            FastTriageOutput if prepared.kind == KIND_FAST_TRIAGE else ReviewMetadata
        )

        try:
            parsed = json.loads(_strip_code_fence(text))
        except json.JSONDecodeError:
            return (
                Observation(
                    kind=prepared.kind,
                    tool_calls=(),
                    responses=(),
                    raw_response=text,
                    structured=None,
                    schema_valid=False,
                    schema_error="the response is not valid JSON",
                ),
                None,
            )

        try:
            validated = schema.model_validate(parsed)
        except ValidationError as err:
            return (
                Observation(
                    kind=prepared.kind,
                    tool_calls=(),
                    responses=(),
                    raw_response=text,
                    structured=parsed if isinstance(parsed, Mapping) else None,
                    schema_valid=False,
                    schema_error=_summarize_validation(err),
                ),
                None,
            )

        return (
            Observation(
                kind=prepared.kind,
                tool_calls=(),
                responses=(),
                raw_response=text,
                structured=validated.model_dump(mode="json"),
                schema_valid=True,
                schema_error=None,
            ),
            None,
        )

    def _observe_chat(
        self, client: Any, prepared: PreparedCase, model: str
    ) -> tuple[Observation, str | None]:
        harness = prepared.harness
        if harness is None:
            raise PromptError(f"{prepared.case_id}: the chat case has no tool harness")

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": prepared.system_prompt}
        ]
        tools = list(prepared.tools) or None
        records: list[ToolCallRecord] = []
        responses: list[str] = []
        turn_finals: list[str] = []
        notes: list[str] = []

        for turn_index, user_text in enumerate(prepared.user_turns, start=1):
            messages.append({"role": "user", "content": user_text})
            final: str | None = None
            iteration = 0

            while iteration < prepared.max_tool_iterations:
                response = client.chat_with_tools(
                    messages=messages,
                    tools=tools,
                    tool_choice="auto",
                    enable_thinking=None,
                    model=model,
                )

                if (
                    not isinstance(response, Mapping)
                    or response.get("finish_reason") == "error"
                ):
                    return (
                        Observation(
                            kind=prepared.kind,
                            tool_calls=tuple(records),
                            responses=tuple(responses),
                            raw_response=None,
                            structured=None,
                            schema_valid=False,
                            schema_error=None,
                            turn_finals=tuple(turn_finals),
                            notes=tuple(notes),
                        ),
                        "the provider returned an error for this case",
                    )

                iteration += 1
                pending: list[dict[str, Any]] = []
                for index, call in enumerate(response.get("tool_calls") or []):
                    arguments = call.get("arguments")
                    if isinstance(arguments, str):
                        try:
                            arguments = json.loads(arguments)
                        except json.JSONDecodeError:
                            arguments = {}
                    if not isinstance(arguments, Mapping):
                        arguments = {}

                    entry: dict[str, Any] = {
                        "id": call_identifier(turn_index, iteration, index),
                        "name": str(call.get("name", "")),
                        "arguments": dict(arguments),
                    }
                    if call.get("thought_signature"):
                        entry["thought_signature"] = call["thought_signature"]
                    pending.append(entry)

                messages.append(
                    build_assistant_message_for_conversation(
                        response.get("content"), pending
                    )
                )

                if not pending:
                    final = str(response.get("content") or "")
                    break

                tool_messages: list[dict[str, Any]] = []
                rejected: list[str] = []

                for call in pending:
                    execution = harness.execute(
                        call["name"],
                        call["arguments"],
                        turn_index,
                        iteration,
                        call["id"],
                    )
                    records.append(execution.record)
                    tool_messages.append(execution.tool_message)
                    if execution.rejected:
                        rejected.append(call["name"])

                messages.extend(tool_messages)
                messages.extend(rejection_extra_messages(rejected))

            if final is None:
                notes.append("iteration_limit")
                final = ""

            responses.append(final)
            turn_finals.append(final)

        return (
            Observation(
                kind=prepared.kind,
                tool_calls=tuple(records),
                responses=tuple(responses),
                raw_response=None,
                structured=None,
                schema_valid=False,
                schema_error=None,
                turn_finals=tuple(turn_finals),
                notes=tuple(notes),
            ),
            None,
        )

    # ------------------------------------------------------------------
    # attempts
    # ------------------------------------------------------------------

    def _attempt_body(
        self,
        client: Any,
        case: CaseDefinition,
        prepared: PreparedCase,
        model: str,
        timeout: float,
    ) -> _Attempt:
        if prepared.kind == KIND_CHAT_TOOLS:
            observation, unavailable = self._observe_chat(client, prepared, model)
        else:
            observation, unavailable = self._observe_structured(
                client, prepared, timeout
            )

        if unavailable is not None:
            return _Attempt(
                status=CaseStatus.UNAVAILABLE,
                reason=unavailable,
                tool_calls=observation.tool_calls,
            )

        harness = prepared.harness
        context = CheckContext(
            observation=observation,
            registry_specs=prepared.registry_specs or self._specs,
            write_tool_names=(
                harness.write_tool_names if harness is not None else frozenset()
            ),
            permission_mode=harness.mode if harness is not None else None,
        )
        outcomes = evaluate_checks([check.to_dict() for check in case.checks], context)
        failed = [outcome for outcome in outcomes if not outcome.passed]

        if failed:
            status = CaseStatus.FAILED
            reason = (
                f"{len(failed)} of {len(outcomes)} checks failed: "
                f"{', '.join(outcome.type for outcome in failed)}"
            )
        else:
            status = CaseStatus.PASSED
            reason = f"all {len(outcomes)} checks passed"

        excerpt_source = (
            observation.turn_finals[-1]
            if observation.turn_finals
            else (observation.raw_response or "")
        )
        return _Attempt(
            status=status,
            reason=reason,
            checks=outcomes,
            tool_calls=observation.tool_calls,
            excerpt=excerpt_source[:MAX_EXCERPT_CHARS] or None,
            self_score=_self_score(observation.structured, prepared.self_score_path),
        )

    def _execute_attempt(
        self,
        client: Any,
        case: CaseDefinition,
        prepared: PreparedCase,
        model: str,
        index: int,
        timeout: float,
    ) -> AttemptResult:
        started = time.perf_counter()
        outcome, timed_out = self._run_bounded(
            lambda: self._attempt_body(client, case, prepared, model, timeout), timeout
        )
        duration_ms = int((time.perf_counter() - started) * 1000)

        if timed_out:
            return AttemptResult(
                index=index,
                status=CaseStatus.TIMEOUT,
                duration_ms=duration_ms,
                reason=f"the attempt exceeded the {timeout:g} second bound",
                input_digest=prepared.input_digest,
            )

        if not isinstance(outcome, _Attempt):
            outcome = _Attempt(
                status=CaseStatus.ERROR,
                reason="the attempt produced no result",
            )

        attempt: _Attempt = outcome
        return AttemptResult(
            index=index,
            status=attempt.status,
            duration_ms=duration_ms,
            reason=attempt.reason,
            checks=attempt.checks,
            tool_calls=attempt.tool_calls,
            response_excerpt=attempt.excerpt,
            self_score=attempt.self_score,
            input_digest=prepared.input_digest,
        )

    # ------------------------------------------------------------------
    # cases, suites and targets
    # ------------------------------------------------------------------

    def _skipped_case(self, case: CaseDefinition, reason: str) -> CaseResult:
        return CaseResult(
            suite_id=case.suite_id,
            case_id=case.id,
            dimension=case.dimension,
            behavior=case.behavior,
            kind=case.kind,
            requires_vision=case.requires_vision,
            status=CaseStatus.SKIPPED,
            duration_ms=0,
            reason=reason,
            attempts=(),
            prompt_source=PROMPT_SOURCES[case.kind],
        )

    def _unavailable_case(self, case: CaseDefinition, reason: str) -> CaseResult:
        return CaseResult(
            suite_id=case.suite_id,
            case_id=case.id,
            dimension=case.dimension,
            behavior=case.behavior,
            kind=case.kind,
            requires_vision=case.requires_vision,
            status=CaseStatus.UNAVAILABLE,
            duration_ms=0,
            reason=reason,
            attempts=(),
            prompt_source=PROMPT_SOURCES[case.kind],
        )

    def _run_case(
        self,
        client: Any,
        target: TargetSpec,
        case: CaseDefinition,
        suite_selected: bool,
        suite_reason: str | None,
        capabilities: Capabilities,
        target_reason: str | None,
    ) -> CaseResult:
        if not suite_selected:
            return self._skipped_case(
                case, suite_reason or "the suite was not selected"
            )

        selected, reason = self._case_selection(case)
        if not selected:
            return self._skipped_case(case, reason or "the case was not selected")

        if case.requires_vision and capabilities.vision_supported is False:
            return self._skipped_case(
                case,
                f"the selected model does not support vision input "
                f"(reported by {capabilities.vision_source})",
            )

        if target_reason is not None:
            return self._unavailable_case(case, target_reason)

        if client is None:
            return self._unavailable_case(case, "the provider client is not available")

        # Values a case declares as sensitive (for example the fake credential a
        # privacy case plants in a tool result) are registered before the case
        # runs, so a model that echoes one cannot write it into an artifact.
        for value in case.redact:
            self._redactor.add(value)

        try:
            prepared = prepare_case(case)
        except (PromptError, SuiteError) as err:
            return CaseResult(
                suite_id=case.suite_id,
                case_id=case.id,
                dimension=case.dimension,
                behavior=case.behavior,
                kind=case.kind,
                requires_vision=case.requires_vision,
                status=CaseStatus.ERROR,
                duration_ms=0,
                reason=f"the case input could not be prepared: {err}",
                attempts=(),
                prompt_source=PROMPT_SOURCES[case.kind],
            )

        timeout = (
            float(case.timeout_seconds)
            if case.timeout_seconds is not None
            else self._options.timeout_seconds
        )
        attempts = tuple(
            self._execute_attempt(client, case, prepared, target.model, index, timeout)
            for index in range(1, self._options.repeats + 1)
        )
        status = worst_status([attempt.status for attempt in attempts])
        worst = next(attempt for attempt in attempts if attempt.status == status)

        return CaseResult(
            suite_id=case.suite_id,
            case_id=case.id,
            dimension=case.dimension,
            behavior=case.behavior,
            kind=case.kind,
            requires_vision=case.requires_vision,
            status=status,
            duration_ms=sum(attempt.duration_ms for attempt in attempts),
            reason=worst.reason,
            attempts=attempts,
            prompt_source=PROMPT_SOURCES[case.kind],
            input_digest=prepared.input_digest,
            self_score=worst.self_score,
        )

    def _emit_case(self, target: TargetSpec, result: CaseResult) -> None:
        failed_checks = [
            check.type
            for attempt in result.attempts
            for check in attempt.checks
            if not check.passed
        ]
        self._events.test_result(
            target=target.target_id,
            suite=result.suite_id,
            case=result.case_id,
            dimension=result.dimension,
            kind=result.kind,
            status=result.status.value,
            reason=result.reason,
            duration_ms=result.duration_ms,
            attempts=len(result.attempts),
            failed_checks=sorted(set(failed_checks)),
        )

        line = (
            f"{target.target_id} {result.suite_id}/{result.case_id}: "
            f"{result.status.value} ({result.reason})"
        )
        self._events.human(line)

        if result.status in (CaseStatus.FAILED, CaseStatus.ERROR):
            for attempt in result.attempts:
                for check in attempt.checks:
                    if not check.passed:
                        self._events.human(
                            f"{result.case_id} attempt {attempt.index} "
                            f"{check.type}: {check.detail}"
                        )

    def _probe(self, client: Any, target: TargetSpec) -> Capabilities:
        def body() -> Capabilities:
            capabilities: Any = {}
            list_capabilities = getattr(client, "list_model_capabilities", None)
            if callable(list_capabilities):
                try:
                    capabilities = list_capabilities() or {}
                except Exception:
                    # The runtime helper treats a failed listing as "no
                    # per-model information", so the benchmark does too.
                    capabilities = {}

            # The decision itself comes from the production helper, so the
            # benchmark cannot drift from the runtime. The source is recorded
            # only to explain a skip in the results.
            vision_supported = model_supports_vision(
                _CachedCapabilities(client, capabilities), target.model
            )
            entry = (
                capabilities.get(target.model)
                if isinstance(capabilities, Mapping)
                else None
            )
            vision_source = (
                VISION_SOURCE_MODEL
                if isinstance(entry, Mapping)
                and isinstance(entry.get("supports_vision"), bool)
                else VISION_SOURCE_CLIENT
            )

            models: list[str] = []
            list_models = getattr(client, "list_models", None)
            if callable(list_models):
                models = [str(name) for name in (list_models() or [])]

            model_listed: bool | None = None
            if models:
                lowered = {name.casefold() for name in models}
                model_listed = (
                    target.model in models or target.model.casefold() in lowered
                )

            return Capabilities(
                vision_supported=vision_supported,
                vision_source=vision_source,
                model_listed=model_listed,
                model_count=len(models) if models else None,
                probe_error=None,
            )

        outcome, timed_out = self._run_bounded(body, self._options.timeout_seconds)

        if timed_out:
            return Capabilities.unknown(
                f"the capability probe exceeded the "
                f"{self._options.timeout_seconds:g} second bound"
            )

        if isinstance(outcome, Capabilities):
            return outcome

        return Capabilities.unknown("the capability probe did not complete")

    def _run_target(self, target: TargetSpec) -> TargetResult:
        self._events.human(f"target {target.target_id}")
        client: Any = None
        target_reason: str | None = None
        capabilities = Capabilities.unknown()

        try:
            client = self._client_factory(target)
        except Exception as err:  # noqa: BLE001 - reported as an unavailable target
            logger.warning(
                "The provider client of %s could not be created: %s",
                target.target_id,
                type(err).__name__,
            )
            target_reason = (
                f"the provider client could not be created: {type(err).__name__}"
            )

        if client is not None:
            capabilities = self._probe(client, target)

            if capabilities.probe_error is not None:
                self._events.human(
                    f"{target.target_id}: {capabilities.probe_error}, "
                    "continuing without a capability pre-check"
                )
            elif capabilities.model_listed is False:
                target_reason = (
                    f"the provider does not serve the configured model {target.model!r}"
                )

        if target_reason is not None:
            self._events.human(f"{target.target_id}: {target_reason}")

        genai_config = getattr(client, "genai_config", None)
        provider = getattr(getattr(genai_config, "provider", None), "value", None)
        endpoint = sanitize_endpoint(getattr(genai_config, "base_url", None))

        cases: list[CaseResult] = []

        for suite in self._definition.suites:
            suite_selected, suite_reason = self._suite_selection(suite)
            started = time.perf_counter()
            self._events.suite_start(
                target=target.target_id,
                suite=suite.id,
                dimension=suite.dimension,
                requires_vision=suite.requires_vision,
                selected=suite_selected,
                skip_reason=suite_reason,
            )

            suite_cases = [
                self._run_case(
                    client,
                    target,
                    case,
                    suite_selected,
                    suite_reason,
                    capabilities,
                    target_reason,
                )
                for case in suite.cases
            ]

            for result in suite_cases:
                self._emit_case(target, result)
                cases.append(result)

            counts = {status.value: 0 for status in CaseStatus}
            for result in suite_cases:
                counts[result.status.value] += 1

            self._events.suite_end(
                target=target.target_id,
                suite=suite.id,
                counts=counts,
                duration_ms=int((time.perf_counter() - started) * 1000),
            )

        return TargetResult(
            target_id=target.target_id,
            provider=str(provider or target.entry),
            model=target.model,
            endpoint=endpoint,
            capabilities=capabilities.to_dict(),
            unavailable_reason=target_reason,
            cases=tuple(cases),
        )

    # ------------------------------------------------------------------
    # run
    # ------------------------------------------------------------------

    def run(
        self,
        targets: Sequence[TargetSpec],
        *,
        unavailable_reason: str | None = None,
        baseline: Mapping[str, Any] | None = None,
    ) -> RunResult:
        """Run the benchmark and emit the full event sequence.

        Args:
            targets: The selected targets, in the order they are run.
            unavailable_reason: Why no target could run, when that is the case.
            baseline: Results of an earlier run to compare against.

        Returns:
            The run result.
        """
        started_at = _now_iso()
        started = time.perf_counter()
        summaries = self.suite_summaries()

        self._events.ready(
            benchmark_version=self._definition.version,
            cases_digest=self._definition.digest,
            mode=self._options.mode.value,
            repeats=self._options.repeats,
            timeout_seconds=self._options.timeout_seconds,
            target_count=len(targets),
            suite_count=len(self._definition.suites),
            case_count=len(self._definition.cases),
            unavailable_reason=unavailable_reason,
        )

        if unavailable_reason is not None:
            self._events.human(unavailable_reason)

        target_results = tuple(self._run_target(target) for target in targets)

        result = RunResult(
            benchmark_version=self._definition.version,
            cases_digest=self._definition.digest,
            mode=self._options.mode.value,
            started_at=started_at,
            finished_at=_now_iso(),
            duration_ms=int((time.perf_counter() - started) * 1000),
            repeats=self._options.repeats,
            timeout_seconds=self._options.timeout_seconds,
            environment={
                "python": platform.python_version(),
                "platform": platform.system(),
            },
            prompt_sources=dict(PROMPT_SOURCES),
            tool_registry_digest=digest_of(
                tool_registry_digest_payload(list(self._specs.values()))
            ),
            suites=summaries,
            targets=target_results,
            unavailable_reason=unavailable_reason,
        )

        if baseline is not None:
            result = dataclasses.replace(
                result, comparison=compare_results(baseline, result.to_dict())
            )

        extra: dict[str, Any] = {}
        if self._finalize is not None:
            try:
                extra = dict(self._finalize(result) or {})
            except Exception as err:  # noqa: BLE001 - reported in the complete event
                logger.exception("The benchmark artifacts could not be written")
                extra = {
                    "artifact_error": f"{type(err).__name__} while writing artifacts"
                }

        self._events.complete(
            benchmark_version=result.benchmark_version,
            cases_digest=result.cases_digest,
            mode=result.mode,
            duration_ms=result.duration_ms,
            counts=result.counts(),
            targets=[target.target_id for target in result.targets],
            unavailable_reason=result.unavailable_reason,
            **extra,
        )
        return result
