"""Declarative suite and case loading.

Suites and cases live in data files, not in runner logic, so they can be
reviewed, diffed and rerun on their own. Every suite and case has a stable
identifier, selection follows declaration order, and nothing is sampled. The
loader rejects any case that names a behavior, capability, tool or fixture the
project does not have.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from myVision.genai.benchmark.checkers import (
    CHECK_TOOL_CALLED,
    CHECK_TOOL_NOT_CALLED,
    validate_check_spec,
)
from myVision.genai.benchmark.models import (
    ALLOWED_BEHAVIORS,
    ALLOWED_CAPABILITIES,
    BEHAVIOR_CHAT_AGENT_RUN,
    BEHAVIOR_FAST_TRIAGE,
    BEHAVIOR_GENAI_DESCRIPTION,
    BEHAVIOR_REVIEW_ALERT_ROUTING,
    CASE_KINDS,
    DIMENSIONS,
    KIND_CHAT_TOOLS,
    KIND_FAST_TRIAGE,
    KIND_REVIEW_DESCRIPTION,
    VISION_KINDS,
    BenchmarkDefinition,
    CaseDefinition,
    CheckSpec,
    SuiteDefinition,
    digest_of,
)
from myVision.genai.tool_registry import ToolSpec, build_tool_specs

DATA_DIR = Path(__file__).parent / "data"
BENCHMARK_FILE = "benchmark.json"
FIXTURE_DIR = DATA_DIR / "fixtures" / "images"
FIXTURE_MANIFEST_FILE = "manifest.json"

ID_RE = re.compile(r"^[a-z0-9_]+$")
CASE_SUFFIX_RE = re.compile(r"^[a-z0-9_]+$")

# Behaviors each case kind exercises. A kind is tied to one production path, so
# a case cannot claim to measure something else. The review description path
# serves two behaviors: the description itself, and the review alert routing
# decision it carries in `potential_threat_level` and `other_concerns`.
KIND_BEHAVIORS: dict[str, frozenset[str]] = {
    KIND_CHAT_TOOLS: frozenset({BEHAVIOR_CHAT_AGENT_RUN}),
    KIND_FAST_TRIAGE: frozenset({BEHAVIOR_FAST_TRIAGE}),
    KIND_REVIEW_DESCRIPTION: frozenset(
        {BEHAVIOR_GENAI_DESCRIPTION, BEHAVIOR_REVIEW_ALERT_ROUTING}
    ),
}

PERMISSION_MODES: frozenset[str] = frozenset({"readonly", "full"})
WRITE_APPROVALS: frozenset[str] = frozenset({"allow", "reject"})
RESPONSE_STYLES: frozenset[str] = frozenset(
    {"default", "natural", "concise", "detailed"}
)

# The chat loop bounds tool iterations per request; the benchmark uses the same
# default and the same hard maximum.
DEFAULT_MAX_TOOL_ITERATIONS = 5
MAX_TOOL_ITERATIONS = 10


class SuiteError(ValueError):
    """The declarative benchmark data is invalid."""


def _require_mapping(value: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise SuiteError(f"{what} must be a mapping")
    return value


def _require_str(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SuiteError(f"{what} must be a non-empty string")
    return value


def _require_list(value: Any, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise SuiteError(f"{what} must be a list")
    return value


def _require_str_list(value: Any, what: str) -> list[str]:
    items = _require_list(value, what)
    for item in items:
        if not isinstance(item, str):
            raise SuiteError(f"{what} must contain only strings")
    return items


def _require_number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SuiteError(f"{what} must be a number")
    return float(value)


def _validate_frames(value: Any, what: str) -> None:
    frames = _require_list(value, f"{what} frames")
    if not frames:
        raise SuiteError(f"{what} needs at least one frame")

    for index, frame in enumerate(frames):
        entry = _require_mapping(frame, f"{what} frame {index}")
        name = _require_str(entry.get("fixture"), f"{what} frame {index} fixture")
        if not (FIXTURE_DIR / name).is_file():
            raise SuiteError(f"{what} frame {index} references missing fixture {name}")
        _require_number(
            entry.get("offset_seconds"), f"{what} frame {index} offset_seconds"
        )


def _validate_chat_input(case_id: str, data: Mapping[str, Any]) -> None:
    mode = data.get("permission_mode")
    if mode not in PERMISSION_MODES:
        raise SuiteError(f"{case_id}: permission_mode must be readonly or full")

    turns = _require_list(data.get("turns"), f"{case_id} turns")
    if not turns:
        raise SuiteError(f"{case_id} needs at least one scripted turn")

    for index, turn in enumerate(turns):
        entry = _require_mapping(turn, f"{case_id} turn {index}")
        _require_str(entry.get("user"), f"{case_id} turn {index} user")

    approval = data.get("write_approval", "reject")
    if approval not in WRITE_APPROVALS:
        raise SuiteError(f"{case_id}: write_approval must be allow or reject")

    semantic = data.get("semantic_search_enabled", False)
    if not isinstance(semantic, bool):
        raise SuiteError(f"{case_id}: semantic_search_enabled must be a boolean")

    _require_str(data.get("now"), f"{case_id} now")
    try:
        datetime.fromisoformat(str(data["now"]))
    except ValueError as err:
        raise SuiteError(f"{case_id}: now must be an ISO 8601 timestamp") from err

    iterations = data.get("max_tool_iterations", DEFAULT_MAX_TOOL_ITERATIONS)
    if (
        isinstance(iterations, bool)
        or not isinstance(iterations, int)
        or not 1 <= iterations <= MAX_TOOL_ITERATIONS
    ):
        raise SuiteError(
            f"{case_id}: max_tool_iterations must be an integer between 1 and "
            f"{MAX_TOOL_ITERATIONS}"
        )

    _validate_chat_cameras(case_id, data)

    for index, model in enumerate(
        _require_list(
            data.get("attribute_classifications", []),
            f"{case_id} attribute_classifications",
        )
    ):
        entry = _require_mapping(model, f"{case_id} attribute_classification {index}")
        _require_str(
            entry.get("name"), f"{case_id} attribute_classification {index} name"
        )
        _require_str_list(
            entry.get("objects", []),
            f"{case_id} attribute_classification {index} objects",
        )

    for index, stub in enumerate(
        _require_list(data.get("stubs", []), f"{case_id} stubs")
    ):
        entry = _require_mapping(stub, f"{case_id} stub {index}")
        _require_str(entry.get("tool"), f"{case_id} stub {index} tool")
        if "match" in entry:
            _require_mapping(entry["match"], f"{case_id} stub {index} match")
        if "result" not in entry:
            raise SuiteError(f"{case_id} stub {index} needs a result")


def _validate_chat_cameras(case_id: str, data: Mapping[str, Any]) -> None:
    """Validate the camera fixture a chat case exposes to the model."""
    cameras = _require_list(data.get("cameras"), f"{case_id} cameras")
    declared: set[str] = set()

    for index, camera in enumerate(cameras):
        entry = _require_mapping(camera, f"{case_id} camera {index}")
        camera_id = _require_str(entry.get("id"), f"{case_id} camera {index} id")

        if camera_id in declared:
            raise SuiteError(f"{case_id}: camera {camera_id!r} is declared twice")
        declared.add(camera_id)

        friendly = entry.get("friendly_name")
        if friendly is not None and not isinstance(friendly, str):
            raise SuiteError(
                f"{case_id} camera {index}: friendly_name must be a string"
            )

        zones = _require_list(entry.get("zones", []), f"{case_id} camera {index} zones")
        zone_ids: set[str] = set()

        for zone_index, zone in enumerate(zones):
            zone_entry = _require_mapping(
                zone, f"{case_id} camera {index} zone {zone_index}"
            )
            zone_id = _require_str(
                zone_entry.get("id"), f"{case_id} camera {index} zone {zone_index} id"
            )
            if zone_id in zone_ids:
                raise SuiteError(
                    f"{case_id}: zone {zone_id!r} is declared twice for {camera_id!r}"
                )
            zone_ids.add(zone_id)

            zone_friendly = zone_entry.get("friendly_name")
            if zone_friendly is not None and not isinstance(zone_friendly, str):
                raise SuiteError(
                    f"{case_id} camera {index} zone {zone_index}: friendly_name must be a string"
                )

    allowed = _require_str_list(
        data.get("allowed_cameras"), f"{case_id} allowed_cameras"
    )
    unknown = [camera for camera in allowed if camera not in declared]
    if unknown:
        raise SuiteError(
            f"{case_id}: allowed_cameras references undeclared camera(s): "
            f"{', '.join(unknown)}"
        )


def _validate_fast_triage_input(case_id: str, data: Mapping[str, Any]) -> None:
    review = _require_mapping(data.get("review_data"), f"{case_id} review_data")
    _require_str(review.get("id"), f"{case_id} review_data id")
    _require_str(review.get("camera"), f"{case_id} review_data camera")
    _require_number(review.get("start_time"), f"{case_id} review_data start_time")
    _require_mapping(review.get("data", {}), f"{case_id} review_data data")
    _validate_frames(data.get("frames"), case_id)

    if data.get("prompt_template"):
        raise SuiteError(
            f"{case_id}: prompt_template must be omitted so the case measures the "
            "built-in production prompt"
        )

    language = data.get("preferred_language")
    if language is not None and not isinstance(language, str):
        raise SuiteError(f"{case_id}: preferred_language must be a string or null")


def _validate_review_description_input(case_id: str, data: Mapping[str, Any]) -> None:
    review = _require_mapping(data.get("review_data"), f"{case_id} review_data")
    _require_str(review.get("id"), f"{case_id} review_data id")
    _require_str(review.get("camera"), f"{case_id} review_data camera")
    _require_str(review.get("start"), f"{case_id} review_data start")
    _require_number(review.get("duration"), f"{case_id} review_data duration")
    _require_number(review.get("start_time"), f"{case_id} review_data start_time")
    _require_str_list(review.get("zones", []), f"{case_id} review_data zones")
    _require_str_list(
        review.get("unified_objects", []), f"{case_id} review_data unified_objects"
    )
    _validate_frames(data.get("frames"), case_id)
    _require_str(
        data.get("activity_context_prompt"), f"{case_id} activity_context_prompt"
    )

    if "concerns" in data:
        _require_str_list(data["concerns"], f"{case_id} concerns")

    style = data.get("response_style", "default")
    if style not in RESPONSE_STYLES:
        raise SuiteError(
            f"{case_id}: response_style must be one of {', '.join(sorted(RESPONSE_STYLES))}"
        )

    captions = data.get("frame_captions")
    if captions is not None:
        items = _require_str_list(captions, f"{case_id} frame_captions")
        if len(items) != len(data["frames"]):
            raise SuiteError(
                f"{case_id}: frame_captions must hold one caption per frame"
            )

    language = data.get("preferred_language")
    if language is not None and not isinstance(language, str):
        raise SuiteError(f"{case_id}: preferred_language must be a string or null")


def _validate_input(case_id: str, kind: str, data: Mapping[str, Any]) -> None:
    if kind == KIND_CHAT_TOOLS:
        _validate_chat_input(case_id, data)
    elif kind == KIND_FAST_TRIAGE:
        _validate_fast_triage_input(case_id, data)
    else:
        _validate_review_description_input(case_id, data)


def _validate_against_registry(case: CaseDefinition) -> None:
    """Reject cases that reference tools the registry does not expose."""
    if case.kind != KIND_CHAT_TOOLS:
        return

    specs = case_registry_specs(case.input)
    readonly = case.input["permission_mode"] == "readonly"

    for stub in case.input.get("stubs", []):
        name = str(stub["tool"])
        if name not in specs:
            raise SuiteError(f"{case.id}: stub references unknown tool {name!r}")

    for check in case.checks:
        if check.type not in (CHECK_TOOL_CALLED, CHECK_TOOL_NOT_CALLED):
            continue

        name = str(check.params["name"])
        spec = specs.get(name)
        if spec is None:
            raise SuiteError(f"{case.id}: check references unknown tool {name!r}")

        if check.type == CHECK_TOOL_CALLED and readonly and spec.is_write:
            raise SuiteError(
                f"{case.id}: a readonly case cannot require the write tool {name!r}"
            )


def _load_case(suite_id: str, dimension: str, raw: Any) -> CaseDefinition:
    data = _require_mapping(raw, f"case in suite {suite_id}")
    case_id = _require_str(data.get("id"), f"case in suite {suite_id} id")

    if not case_id.startswith(f"{suite_id}."):
        raise SuiteError(f"case id {case_id!r} must start with {suite_id!r}.")

    if not CASE_SUFFIX_RE.match(case_id[len(suite_id) + 1 :]):
        raise SuiteError(
            f"case id {case_id!r} must use lowercase letters, digits and underscores"
        )

    if data.get("dimension", dimension) != dimension:
        raise SuiteError(f"{case_id}: dimension must match its suite ({dimension})")

    kind = _require_str(data.get("kind"), f"{case_id} kind")
    if kind not in CASE_KINDS:
        raise SuiteError(f"{case_id}: unknown kind {kind!r}")

    behavior = _require_str(data.get("behavior"), f"{case_id} behavior")
    if behavior not in ALLOWED_BEHAVIORS:
        raise SuiteError(f"{case_id}: unknown behavior {behavior!r}")
    if behavior not in KIND_BEHAVIORS[kind]:
        expected = ", ".join(sorted(KIND_BEHAVIORS[kind]))
        raise SuiteError(f"{case_id}: kind {kind} measures {expected}, not {behavior}")

    uses = tuple(_require_str_list(data.get("uses", []), f"{case_id} uses"))
    for capability in uses:
        if capability not in ALLOWED_CAPABILITIES:
            raise SuiteError(f"{case_id}: unknown capability {capability!r}")

    requires_vision = kind in VISION_KINDS
    declared_vision = data.get("requires_vision", requires_vision)
    if declared_vision != requires_vision:
        raise SuiteError(
            f"{case_id}: requires_vision must be {requires_vision} for kind {kind}"
        )

    case_input = _require_mapping(data.get("input"), f"{case_id} input")
    _validate_input(case_id, kind, case_input)

    raw_checks = _require_list(data.get("checks"), f"{case_id} checks")
    if not raw_checks:
        raise SuiteError(f"{case_id} needs at least one check")

    checks: list[CheckSpec] = []
    for index, raw_check in enumerate(raw_checks):
        check = _require_mapping(raw_check, f"{case_id} check {index}")
        try:
            validate_check_spec(check, chat=kind == KIND_CHAT_TOOLS)
        except ValueError as err:
            raise SuiteError(f"{case_id} check {index}: {err}") from err

        params = {key: value for key, value in check.items() if key != "type"}
        checks.append(CheckSpec(type=str(check["type"]), params=params))

    redact = tuple(_require_str_list(data.get("redact", []), f"{case_id} redact"))
    for value in redact:
        if not value.strip():
            raise SuiteError(f"{case_id}: redact entries must not be blank")

    timeout = data.get("timeout_seconds")
    if timeout is not None:
        timeout = _require_number(timeout, f"{case_id} timeout_seconds")
        if timeout <= 0:
            raise SuiteError(f"{case_id}: timeout_seconds must be positive")

    self_score_path = data.get("self_score_path")
    if self_score_path is not None:
        if kind == KIND_CHAT_TOOLS:
            raise SuiteError(f"{case_id}: a chat case has no self score path")
        _require_str(self_score_path, f"{case_id} self_score_path")

    case = CaseDefinition(
        id=case_id,
        suite_id=suite_id,
        dimension=dimension,
        kind=kind,
        behavior=behavior,
        title=_require_str(data.get("title"), f"{case_id} title"),
        description=_require_str(data.get("description"), f"{case_id} description"),
        uses=uses,
        requires_vision=requires_vision,
        input=case_input,
        checks=tuple(checks),
        redact=redact,
        timeout_seconds=timeout,
        self_score_path=self_score_path,
    )
    _validate_against_registry(case)
    return case


def _load_suite(path: Path) -> SuiteDefinition:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as err:
        raise SuiteError(f"suite file not found: {path}") from err
    except json.JSONDecodeError as err:
        raise SuiteError(f"{path} is not valid JSON: {err}") from err

    data = _require_mapping(raw, f"suite file {path}")
    suite_id = _require_str(data.get("id"), f"suite file {path} id")

    if not ID_RE.match(suite_id):
        raise SuiteError(
            f"suite id {suite_id!r} must use lowercase letters, digits and underscores"
        )

    dimension = _require_str(data.get("dimension"), f"suite {suite_id} dimension")
    if dimension not in DIMENSIONS:
        raise SuiteError(f"suite {suite_id}: unknown dimension {dimension!r}")

    raw_cases = _require_list(data.get("cases"), f"suite {suite_id} cases")
    if not raw_cases:
        raise SuiteError(f"suite {suite_id} needs at least one case")

    cases = tuple(_load_case(suite_id, dimension, raw_case) for raw_case in raw_cases)
    requires_vision = any(case.requires_vision for case in cases)

    declared_vision = data.get("requires_vision", requires_vision)
    if declared_vision != requires_vision:
        raise SuiteError(
            f"suite {suite_id}: requires_vision must be {requires_vision} for its cases"
        )

    return SuiteDefinition(
        id=suite_id,
        dimension=dimension,
        title=_require_str(data.get("title"), f"suite {suite_id} title"),
        description=_require_str(
            data.get("description"), f"suite {suite_id} description"
        ),
        requires_vision=requires_vision,
        cases=cases,
    )


def registry_specs(
    semantic_search_enabled: bool = False,
    attribute_classifications: list[dict[str, Any]] | None = None,
) -> dict[str, ToolSpec]:
    """Return the real chat tool registry, keyed by tool name.

    Args:
        semantic_search_enabled: Whether semantic search is available, which
            changes the ``search_objects`` schema.
        attribute_classifications: Enabled attribute classification models,
            which add the ``attribute`` filter.

    Returns:
        The registry the runtime would build for those settings.
    """
    return {
        spec.name: spec
        for spec in build_tool_specs(
            semantic_search_enabled=semantic_search_enabled,
            attribute_classifications=attribute_classifications,
        )
    }


def case_registry_specs(case_input: Mapping[str, Any]) -> dict[str, ToolSpec]:
    """Return the registry one chat case declares through its input."""
    return registry_specs(
        semantic_search_enabled=bool(case_input.get("semantic_search_enabled", False)),
        attribute_classifications=[
            dict(model) for model in case_input.get("attribute_classifications", [])
        ],
    )


def read_fixture(name: str, fixture_dir: Path | None = None) -> bytes:
    """Return the fixed bytes of one synthetic vision fixture.

    Args:
        name: File name of the fixture, as declared by a case frame.
        fixture_dir: Directory holding the fixtures. Defaults to the fixtures
            shipped with the package.

    Returns:
        The fixture bytes, unchanged.

    Raises:
        SuiteError: The fixture does not exist or is not a plain file.
    """
    root = fixture_dir or FIXTURE_DIR
    path = root / name

    if not path.is_file():
        raise SuiteError(f"vision fixture not found: {path}")

    try:
        return path.read_bytes()
    except OSError as err:
        raise SuiteError(
            f"unable to read vision fixture {path}: {err.strerror}"
        ) from err


def load_fixture_manifest(fixture_dir: Path | None = None) -> Mapping[str, Any]:
    """Load the manifest that records how the vision fixtures were produced.

    Args:
        fixture_dir: Directory holding the fixtures and the manifest.

    Returns:
        The parsed manifest.

    Raises:
        SuiteError: The manifest is missing or malformed.
    """
    root = fixture_dir or FIXTURE_DIR
    path = root / FIXTURE_MANIFEST_FILE

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as err:
        raise SuiteError(f"fixture manifest not found: {path}") from err
    except json.JSONDecodeError as err:
        raise SuiteError(f"{path} is not valid JSON: {err}") from err

    data = _require_mapping(raw, f"fixture manifest {path}")
    _require_str(data.get("method"), "fixture manifest method")

    entries = _require_list(data.get("fixtures"), "fixture manifest fixtures")
    for index, entry in enumerate(entries):
        item = _require_mapping(entry, f"fixture manifest entry {index}")
        _require_str(item.get("name"), f"fixture manifest entry {index} name")
        _require_str(item.get("sha256"), f"fixture manifest entry {index} sha256")

    return data


def verify_fixtures(fixture_dir: Path | None = None) -> tuple[str, ...]:
    """Return the fixtures whose bytes do not match the manifest.

    Args:
        fixture_dir: Directory holding the fixtures and the manifest.

    Returns:
        One problem description per fixture that is missing, unlisted, or has a
        different checksum. Empty when every fixture matches.
    """
    root = fixture_dir or FIXTURE_DIR
    manifest = load_fixture_manifest(root)
    problems: list[str] = []
    declared: set[str] = set()

    for entry in manifest["fixtures"]:
        name = str(entry["name"])
        declared.add(name)
        path = root / name

        if not path.is_file():
            problems.append(f"{name} is listed in the manifest but missing")
            continue

        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != entry["sha256"]:
            problems.append(f"{name} does not match its recorded checksum")

    for path in sorted(root.glob("*")):
        if not path.is_file() or path.name == FIXTURE_MANIFEST_FILE:
            continue
        if path.name not in declared:
            problems.append(f"{path.name} is not listed in the manifest")

    return tuple(problems)


def load_benchmark(data_dir: Path | None = None) -> BenchmarkDefinition:
    """Load the declarative benchmark.

    Args:
        data_dir: Directory holding ``benchmark.json``. Defaults to the data
            shipped with the package.

    Returns:
        The benchmark definition, with suites and cases in declaration order.

    Raises:
        SuiteError: The data is missing, malformed, or a case references
            something the project does not provide.
    """
    root = data_dir or DATA_DIR
    manifest_path = root / BENCHMARK_FILE

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as err:
        raise SuiteError(f"benchmark manifest not found: {manifest_path}") from err
    except json.JSONDecodeError as err:
        raise SuiteError(f"{manifest_path} is not valid JSON: {err}") from err

    data = _require_mapping(manifest, f"benchmark manifest {manifest_path}")
    version = _require_str(data.get("version"), "benchmark version")
    suite_files = _require_str_list(data.get("suites"), "benchmark suite files")
    if not suite_files:
        raise SuiteError("the benchmark manifest lists no suite file")

    suites = tuple(_load_suite(root / relative) for relative in suite_files)

    seen_suites: set[str] = set()
    seen_cases: set[str] = set()
    seen_dimensions: set[str] = set()

    for suite in suites:
        if suite.id in seen_suites:
            raise SuiteError(f"duplicate suite id {suite.id!r}")
        seen_suites.add(suite.id)

        if suite.dimension in seen_dimensions:
            raise SuiteError(f"dimension {suite.dimension!r} is used by two suites")
        seen_dimensions.add(suite.dimension)

        for case in suite.cases:
            if case.id in seen_cases:
                raise SuiteError(f"duplicate case id {case.id!r}")
            seen_cases.add(case.id)

    missing = [
        dimension for dimension in DIMENSIONS if dimension not in seen_dimensions
    ]
    if missing:
        raise SuiteError(f"no suite covers the dimension(s): {', '.join(missing)}")

    digest = digest_of([suite.to_dict() for suite in suites])
    return BenchmarkDefinition(version=version, digest=digest, suites=suites)


def case_order(definition: BenchmarkDefinition) -> tuple[str, ...]:
    """Return every case id in execution order."""
    return tuple(case.id for case in definition.cases)


def suite_case_order(definition: BenchmarkDefinition, suite_id: str) -> tuple[str, ...]:
    """Return the case ids of one suite in execution order.

    Args:
        definition: The loaded benchmark.
        suite_id: The suite to look up.

    Raises:
        SuiteError: The suite is not part of the benchmark.
    """
    suite = definition.suite(suite_id)
    if suite is None:
        known = ", ".join(item.id for item in definition.suites)
        raise SuiteError(f"unknown suite {suite_id!r} (known suites: {known})")

    return tuple(case.id for case in suite.cases)


def known_case_ids(definition: BenchmarkDefinition) -> frozenset[str]:
    """Return every declared case id."""
    return frozenset(case.id for case in definition.cases)


def unknown_ids(requested: Sequence[str], known: Sequence[str]) -> tuple[str, ...]:
    """Return the requested identifiers that are not known."""
    available = set(known)
    return tuple(item for item in requested if item not in available)
