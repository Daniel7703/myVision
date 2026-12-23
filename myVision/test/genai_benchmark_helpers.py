"""Shared stubs and helpers for the GenAI behavior benchmark tests.

Nothing here talks to a provider, a database or a camera: the stub client
answers from a script, records every request it was asked to make, and reports
the capabilities a test wants the runner to see.
"""

from __future__ import annotations

import copy
import dataclasses
import io
import json
import time
from types import SimpleNamespace
from typing import Any
from unittest import mock

from myVision.genai.benchmark.config import TargetSpec
from myVision.genai.benchmark.events import EventStream
from myVision.genai.benchmark.models import BenchmarkDefinition
from myVision.genai.benchmark.redaction import Redactor
from myVision.genai.benchmark.runner import BenchmarkRunner, RunOptions
from myVision.genai.benchmark.suites import load_benchmark

BENCH_MODEL = "bench-model-v1"
BENCH_ENTRY = "bench"
BENCH_TARGET_ID = f"{BENCH_ENTRY}:{BENCH_MODEL}"


def bench_target(model: str = BENCH_MODEL, entry: str = BENCH_ENTRY) -> TargetSpec:
    """Return the target every stubbed run uses."""
    return TargetSpec(entry=entry, model=model)


def tool_call(
    name: str, arguments: dict[str, Any] | None = None, call_id: str = "provider-id"
) -> dict[str, Any]:
    """Return one tool call in the shape a provider reports."""
    return {"id": call_id, "name": name, "arguments": dict(arguments or {})}


def chat_tool_calls(
    *calls: dict[str, Any], content: str | None = None
) -> dict[str, Any]:
    """Return a chat response that asks for tool calls."""
    return {
        "content": content,
        "reasoning": None,
        "tool_calls": list(calls),
        "finish_reason": "tool_calls",
    }


def chat_final(content: str) -> dict[str, Any]:
    """Return a chat response that ends a turn with an answer."""
    return {
        "content": content,
        "reasoning": None,
        "tool_calls": None,
        "finish_reason": "stop",
    }


def chat_error() -> dict[str, Any]:
    """Return the response a provider reports when a request failed."""
    return {
        "content": None,
        "reasoning": None,
        "tool_calls": None,
        "finish_reason": "error",
    }


def fast_triage_payload(**overrides: Any) -> dict[str, Any]:
    """Return a valid fast triage payload with one reported behavior."""
    payload: dict[str, Any] = {
        "title": "Person climbs the perimeter fence",
        "behaviors": [
            {
                "title": "Climbing a fence",
                "confidence": 0.9,
                "evidence": "A person is on top of the fence in both frames.",
            }
        ],
        "summary": "A person climbs over the perimeter fence.",
        "score": 0.9,
        "risk_level": 2,
    }
    payload.update(overrides)
    return payload


def empty_fast_triage_payload(**overrides: Any) -> dict[str, Any]:
    """Return a valid fast triage payload that reports no behavior."""
    payload: dict[str, Any] = {
        "title": "Ordinary walking on the walkway",
        "behaviors": [],
        "summary": "A person walks along the walkway toward the front gate.",
        "score": 0.0,
        "risk_level": 0,
    }
    payload.update(overrides)
    return payload


def review_metadata_payload(**overrides: Any) -> dict[str, Any]:
    """Return a valid review description payload."""
    payload: dict[str, Any] = {
        "observations": [
            "A person walks along the walkway toward the front gate in the first frame.",
            "The same person reaches the front gate and stops there in the second frame.",
            "No other person or object is visible in either frame of the sequence.",
        ],
        "scene": (
            "A person walks along the walkway toward the front gate during the "
            "first frame and reaches the gate in the second frame, where the "
            "person stops. Nothing else changes between the two frames and no "
            "other person or object is visible in the sequence."
        ),
        "title": "Person walks to the front gate",
        "shortSummary": (
            "A person walked along the walkway and stopped at the front gate "
            "during the review window."
        ),
        "confidence": 0.8,
        "potential_threat_level": 0,
        "other_concerns": [],
    }
    payload.update(overrides)
    return payload


def parse_events(text: str) -> list[dict[str, Any]]:
    """Return the events of a captured standard output stream."""
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def subset_definition(
    case_ids: tuple[str, ...] | list[str], definition: BenchmarkDefinition | None = None
) -> BenchmarkDefinition:
    """Return a definition that holds only the named cases, in order."""
    source = definition or load_benchmark()
    wanted = set(case_ids)
    suites = []

    for suite in source.suites:
        cases = tuple(case for case in suite.cases if case.id in wanted)
        if cases:
            suites.append(dataclasses.replace(suite, cases=cases))

    return BenchmarkDefinition(
        version=source.version, digest=source.digest, suites=tuple(suites)
    )


class StubClient:
    """A provider client that answers from a script and records every request."""

    def __init__(
        self,
        *,
        chat_script: list[dict[str, Any]] | None = None,
        structured_responses: list[Any] | None = None,
        capabilities: dict[str, dict[str, bool]] | None = None,
        models: list[str] | None = None,
        model: str = BENCH_MODEL,
        provider: str = "openai",
        base_url: str | None = "https://bench.example.invalid/v1",
        supports_vision: bool = True,
        delay: float = 0.0,
    ) -> None:
        self.genai_config = SimpleNamespace(
            provider=SimpleNamespace(value=provider),
            base_url=base_url,
            model=model,
        )
        self._chat_script = list(chat_script or [])
        self._structured = list(structured_responses or [])
        self._capabilities = dict(capabilities or {})
        self._models = list(models or [])
        self._supports_vision = supports_vision
        self._delay = delay

        self.send_calls: list[dict[str, Any]] = []
        self.chat_calls: list[dict[str, Any]] = []
        self.request_count = 0
        self.capability_calls = 0
        self.model_list_calls = 0

    @property
    def supports_vision(self) -> bool:
        return self._supports_vision

    def list_model_capabilities(self) -> dict[str, dict[str, bool]]:
        self.capability_calls += 1
        return dict(self._capabilities)

    def list_models(self) -> list[str]:
        self.model_list_calls += 1
        return list(self._models)

    def _send(
        self,
        prompt: str,
        images: list[bytes],
        response_format: dict | None = None,
        enable_thinking: bool | None = None,
        image_captions: list[str] | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
    ) -> str | None:
        self.request_count += 1
        self.send_calls.append(
            {
                "prompt": prompt,
                "image_count": len(images),
                "response_format": copy.deepcopy(response_format),
                "enable_thinking": enable_thinking,
                "image_captions": list(image_captions or []),
                "timeout": timeout,
                "max_retries": max_retries,
            }
        )

        if self._delay:
            time.sleep(self._delay)

        if not self._structured:
            return None

        index = min(len(self.send_calls) - 1, len(self._structured) - 1)
        response = self._structured[index]

        if isinstance(response, BaseException):
            raise response

        if callable(response):
            return response(prompt, images, response_format)

        return response

    def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = "auto",
        enable_thinking: bool | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        self.request_count += 1
        self.chat_calls.append(
            {
                "messages": copy.deepcopy(messages),
                "tools": copy.deepcopy(tools),
                "tool_choice": tool_choice,
                "enable_thinking": enable_thinking,
                "model": model,
            }
        )

        if self._delay:
            time.sleep(self._delay)

        if not self._chat_script:
            return chat_final("")

        response = self._chat_script.pop(0)

        if isinstance(response, BaseException):
            raise response

        return response


def structured_responder(
    triage: dict[str, Any] | None = None, review: dict[str, Any] | None = None
) -> Any:
    """Return a ``_send`` responder that answers with the matching schema.

    Args:
        triage: Payload for a fast triage case.
        review: Payload for a review description case.

    Returns:
        A callable the stub client uses instead of a fixed response.
    """

    def responder(
        prompt: str, images: list[bytes], response_format: dict | None
    ) -> str:
        blob = json.dumps(response_format or {})
        payload = triage if "behaviors" in blob else review
        return json.dumps(payload or {})

    return responder


@dataclasses.dataclass
class CliRun:
    """What one command line invocation produced."""

    status: int
    events: list[dict[str, Any]]
    human: str
    created: list[TargetSpec]
    stdout: str


def run_cli(argv: list[str], *, client: Any = None, factory: Any = None) -> CliRun:
    """Run the benchmark command line with a stubbed provider client.

    Args:
        argv: Arguments without the program name.
        client: The stub client every target uses.
        factory: Client factory, when it must differ from returning ``client``.

    Returns:
        The exit status, the parsed events, the human output and the targets a
        client was built for.
    """
    from myVision.genai.benchmark import cli

    out = io.StringIO()
    err = io.StringIO()
    created: list[TargetSpec] = []

    def build(entry: Any, timeout_seconds: float | None = None) -> Any:
        created.append(TargetSpec(entry=entry.name, model=entry.model))
        return factory(entry, timeout_seconds) if factory is not None else client

    with mock.patch.object(cli, "build_client", build):
        status = cli.main(argv, stdout=out, stderr=err)

    text = out.getvalue()
    return CliRun(
        status=status,
        events=parse_events(text),
        human=err.getvalue(),
        created=created,
        stdout=text,
    )


@dataclasses.dataclass
class BenchRun:
    """What one stubbed runner invocation produced."""

    result: Any
    events: list[dict[str, Any]]
    human: str
    stdout: str


def run_benchmark(
    client: Any = None,
    *,
    factory: Any = None,
    definition: BenchmarkDefinition | None = None,
    options: RunOptions | None = None,
    targets: list[TargetSpec] | None = None,
    redactor: Redactor | None = None,
    finalize: Any = None,
    baseline: Any = None,
    unavailable_reason: str | None = None,
) -> BenchRun:
    """Run the benchmark against a stub and return everything it produced.

    Args:
        client: The stub client every target uses.
        factory: Client factory, when it must differ from returning ``client``.
        definition: The benchmark to run. Loaded from the package data by default.
        options: What the caller decided about the run.
        targets: The targets to run. One benchmark target by default.
        redactor: Scrubber for the streams and the artifacts.
        finalize: Called with the finished result before ``complete``.
        baseline: Results of an earlier run to compare against.
        unavailable_reason: Why no target could run.

    Returns:
        The run result, the parsed events, the human readable output and the
        raw standard output text.
    """
    out = io.StringIO()
    err = io.StringIO()
    scrubber = redactor or Redactor()
    runner = BenchmarkRunner(
        definition or load_benchmark(),
        options or RunOptions(),
        EventStream(out, err, scrubber),
        redactor=scrubber,
        client_factory=factory if factory is not None else (lambda spec: client),
        finalize=finalize,
    )
    result = runner.run(
        targets if targets is not None else [bench_target()],
        unavailable_reason=unavailable_reason,
        baseline=baseline,
    )
    text = out.getvalue()
    return BenchRun(
        result=result,
        events=parse_events(text),
        human=err.getvalue(),
        stdout=text,
    )
