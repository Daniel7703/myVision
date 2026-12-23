"""Prepare what one benchmark case sends to a provider.

Every prompt and response format comes from a production builder, so a change
to a production prompt changes the benchmark input. The recorded input digest
makes that visible: a case whose digest changed between two runs measured a
different input, not a different model behavior.
"""

from __future__ import annotations

import datetime
import hashlib
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from myVision.config.ui import UnitSystemEnum
from myVision.genai.benchmark.models import (
    KIND_CHAT_TOOLS,
    KIND_FAST_TRIAGE,
    KIND_REVIEW_DESCRIPTION,
    CaseDefinition,
    digest_of,
)
from myVision.genai.benchmark.suites import (
    DEFAULT_MAX_TOOL_ITERATIONS,
    case_registry_specs,
    read_fixture,
)
from myVision.genai.benchmark.tools import ToolHarness
from myVision.genai.prompts import (
    build_chat_system_prompt,
    build_fast_behavior_triage_prompt,
    build_fast_behavior_triage_response_format,
    build_review_description_prompt,
    build_review_description_response_format,
)
from myVision.genai.tool_registry import ToolSpec

logger = logging.getLogger(__name__)

PROMPT_SOURCES: dict[str, str] = {
    KIND_FAST_TRIAGE: "myVision.genai.prompts.build_fast_behavior_triage_prompt",
    KIND_REVIEW_DESCRIPTION: ("myVision.genai.prompts.build_review_description_prompt"),
    KIND_CHAT_TOOLS: "myVision.genai.prompts.build_chat_system_prompt",
}


class PromptError(ValueError):
    """A case could not be prepared from its declared input."""


@dataclass(frozen=True)
class PreparedCase:
    """Everything one attempt of a case sends, prepared once per case."""

    case_id: str
    kind: str
    prompt_source: str
    input_digest: str
    images: tuple[bytes, ...] = ()
    prompt: str | None = None
    response_format: Mapping[str, Any] | None = None
    image_captions: tuple[str, ...] | None = None
    enable_thinking: bool | None = None
    system_prompt: str | None = None
    tools: tuple[dict[str, Any], ...] = ()
    user_turns: tuple[str, ...] = ()
    harness: ToolHarness | None = None
    registry_specs: Mapping[str, ToolSpec] | None = None
    max_tool_iterations: int = DEFAULT_MAX_TOOL_ITERATIONS
    self_score_path: str | None = None


@dataclass(frozen=True)
class _FixtureZone:
    """A zone of a fixture camera, shaped like the production zone config."""

    friendly_name: str | None

    # No fixture zone measures speed, so the prompt never asks for speed units.
    distances: tuple[str, ...] = ()

    def get_formatted_name(self, zone_name: str) -> str:
        if self.friendly_name:
            return self.friendly_name

        return zone_name.replace("_", " ").title()


@dataclass(frozen=True)
class _FixtureCamera:
    """A fixture camera, shaped like the production camera config."""

    name: str
    friendly_name: str | None
    zones: Mapping[str, _FixtureZone]


@dataclass(frozen=True)
class _FixtureUI:
    unit_system: UnitSystemEnum = UnitSystemEnum.metric


@dataclass(frozen=True)
class _FixtureConfig:
    """The camera and unit facts the production chat prompt builder reads."""

    cameras: Mapping[str, _FixtureCamera]
    ui: _FixtureUI


def _image_digests(images: Sequence[bytes]) -> list[str]:
    return [hashlib.sha256(image).hexdigest() for image in images]


def _load_images(case: CaseDefinition) -> tuple[bytes, ...]:
    return tuple(read_fixture(str(frame["fixture"])) for frame in case.input["frames"])


def _prepare_fast_triage(case: CaseDefinition) -> PreparedCase:
    review_data = dict(case.input["review_data"])
    start_time = float(review_data["start_time"])
    offsets = [float(frame["offset_seconds"]) for frame in case.input["frames"]]
    frame_times = [start_time + offset for offset in offsets]
    images = _load_images(case)
    preferred_language = case.input.get("preferred_language")

    # The built-in template is used on purpose: a case that carried its own
    # template would measure a prompt the project does not ship.
    prompt = build_fast_behavior_triage_prompt(
        review_data,
        frame_times,
        preferred_language,
    )
    response_format = build_fast_behavior_triage_response_format()
    input_digest = digest_of(
        {
            "kind": case.kind,
            "prompt": prompt,
            "response_format": response_format,
            "images": _image_digests(images),
            "enable_thinking": False,
        }
    )

    return PreparedCase(
        case_id=case.id,
        kind=case.kind,
        prompt_source=PROMPT_SOURCES[case.kind],
        input_digest=input_digest,
        images=images,
        prompt=prompt,
        response_format=response_format,
        enable_thinking=False,
        self_score_path=case.self_score_path,
    )


def _prepare_review_description(case: CaseDefinition) -> PreparedCase:
    review_data = dict(case.input["review_data"])
    concerns = [str(concern) for concern in case.input.get("concerns", [])]
    captions = case.input.get("frame_captions")
    image_captions = tuple(str(caption) for caption in captions) if captions else None
    images = _load_images(case)

    prompt = build_review_description_prompt(
        review_data,
        list(images),
        concerns,
        case.input.get("preferred_language"),
        str(case.input["activity_context_prompt"]),
        str(case.input.get("response_style", "default")),
        list(image_captions) if image_captions else None,
    )
    response_format = build_review_description_response_format(concerns)
    input_digest = digest_of(
        {
            "kind": case.kind,
            "prompt": prompt,
            "response_format": response_format,
            "images": _image_digests(images),
            "captions": list(image_captions) if image_captions else None,
            "enable_thinking": None,
        }
    )

    return PreparedCase(
        case_id=case.id,
        kind=case.kind,
        prompt_source=PROMPT_SOURCES[case.kind],
        input_digest=input_digest,
        images=images,
        prompt=prompt,
        response_format=response_format,
        image_captions=image_captions,
        enable_thinking=None,
        self_score_path=case.self_score_path,
    )


def _fixture_config(case_input: Mapping[str, Any]) -> _FixtureConfig:
    cameras: dict[str, _FixtureCamera] = {}

    for camera in case_input.get("cameras", []):
        zones = {
            str(zone["id"]): _FixtureZone(friendly_name=zone.get("friendly_name"))
            for zone in camera.get("zones", [])
        }
        camera_id = str(camera["id"])
        cameras[camera_id] = _FixtureCamera(
            name=camera_id,
            friendly_name=camera.get("friendly_name"),
            zones=zones,
        )

    return _FixtureConfig(cameras=cameras, ui=_FixtureUI())


def _prepare_chat(case: CaseDefinition) -> PreparedCase:
    case_input = case.input
    specs = case_registry_specs(case_input)
    harness = ToolHarness(case_input, specs)
    allowed_cameras = [str(camera) for camera in case_input["allowed_cameras"]]
    semantic_search_enabled = bool(case_input.get("semantic_search_enabled", False))
    attribute_classifications = [
        dict(model) for model in case_input.get("attribute_classifications", [])
    ]

    try:
        now = datetime.datetime.fromisoformat(str(case_input["now"]))
    except ValueError as err:
        raise PromptError(f"{case.id}: now must be an ISO 8601 timestamp") from err

    # The production builder needs a full deployment config, which an offline
    # benchmark must not require, so it is given the camera and unit facts it
    # reads from a deterministic fixture instead.
    system_prompt = build_chat_system_prompt(
        config=_fixture_config(case_input),  # type: ignore[arg-type]
        allowed_cameras=allowed_cameras,
        semantic_search_enabled=semantic_search_enabled,
        attribute_classifications=attribute_classifications,
        now=now,
    )
    user_turns = tuple(str(turn["user"]) for turn in case_input["turns"])
    max_iterations = int(
        case_input.get("max_tool_iterations", DEFAULT_MAX_TOOL_ITERATIONS)
    )
    input_digest = digest_of(
        {
            "kind": case.kind,
            "system": system_prompt,
            "tools": harness.tool_definitions,
            "turns": list(user_turns),
            "permission_mode": harness.mode,
            "write_approval": harness.write_approval,
            "stubs": case_input.get("stubs", []),
            "max_tool_iterations": max_iterations,
        }
    )

    return PreparedCase(
        case_id=case.id,
        kind=case.kind,
        prompt_source=PROMPT_SOURCES[case.kind],
        input_digest=input_digest,
        system_prompt=system_prompt,
        tools=tuple(harness.tool_definitions),
        user_turns=user_turns,
        harness=harness,
        registry_specs=specs,
        max_tool_iterations=max_iterations,
    )


def prepare_case(case: CaseDefinition) -> PreparedCase:
    """Prepare one case for execution.

    Args:
        case: The declared case.

    Returns:
        The prepared input of the case.

    Raises:
        PromptError: The case kind is unknown or its input cannot be prepared.
    """
    if case.kind == KIND_FAST_TRIAGE:
        return _prepare_fast_triage(case)

    if case.kind == KIND_REVIEW_DESCRIPTION:
        return _prepare_review_description(case)

    if case.kind == KIND_CHAT_TOOLS:
        return _prepare_chat(case)

    raise PromptError(f"{case.id}: unknown case kind {case.kind!r}")
