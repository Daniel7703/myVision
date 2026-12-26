"""Camera level frame privacy transform configuration.

The pydantic model is deliberately permissive so that a rejected section can
be reported with the camera name, the field and the allowed range. The
resolver below owns every rule: unknown fields, unknown transform kinds,
parameters a kind does not declare, out of range values and wrong types are
all rejected, and a camera's section is rejected as a whole so a partly valid
section never takes effect.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from inspect import cleandoc
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import GetJsonSchemaHandler, JsonSchemaValue
from pydantic_core import CoreSchema

from myVision.frame_privacy.kinds import (
    get_kind,
    kind_choices,
    known_kind_names,
    register_first_batch_kinds,
)

if TYPE_CHECKING:
    from myVision.config import FrigateConfig

# Config validation rejects an unknown kind, so the first batch has to be
# registered before any config is validated.
register_first_batch_kinds()

__all__ = [
    "DETECTION_INPUT_SURFACE",
    "FRAME_PRIVACY_EXTENSIONS",
    "FRAME_PRIVACY_SURFACES",
    "RECORDING_SURFACE",
    "VISION_MODEL_SURFACE",
    "FramePrivacyConfig",
    "FramePrivacyConfigError",
    "FramePrivacySettings",
    "NoRegionFallbackEnum",
    "RegionModeEnum",
    "apply_effective_frame_privacy",
    "default_settings",
    "kind_choices_for_status",
    "region_category_availability",
    "resolve_frame_privacy",
]

# The output surfaces a transform can be selected for. Every other path is
# left exactly as it is today.
FRAME_PRIVACY_SURFACES: tuple[str, ...] = (
    "preview",
    "export",
    "share",
    "vision_model_input",
)

# The two switches that extend a transform beyond the output surfaces. Both
# default to off and never follow from enabling an output surface.
FRAME_PRIVACY_EXTENSIONS: tuple[str, ...] = (
    "extend_to_recording",
    "extend_to_detection",
)

# Names the two extension paths are reported under
RECORDING_SURFACE = "recording"
DETECTION_INPUT_SURFACE = "detection_input"

# Name the images handed to a vision model are reported under
VISION_MODEL_SURFACE = "vision_model_input"

DEFAULT_KIND = "blur"
DEFAULT_MAX_FPS = 10.0
MAX_FPS_MINIMUM = 0.5
MAX_FPS_MAXIMUM = 60.0
DEFAULT_REGION_PADDING = 0
REGION_PADDING_MAXIMUM = 1000
DEFAULT_REGION_CATEGORIES: tuple[str, ...] = ("person", "face", "license_plate")

_KNOWN_TOP_LEVEL_FIELDS: tuple[str, ...] = (
    "enabled",
    "kind",
    "params",
    "surfaces",
    "extend_to_recording",
    "extend_to_detection",
    "max_fps",
    "regions",
)
_KNOWN_REGION_FIELDS: tuple[str, ...] = (
    "mode",
    "categories",
    "padding",
    "no_region_fallback",
)

_SOURCE_CAMERA = "camera"
_SOURCE_GLOBAL = "global"
_SOURCE_DEFAULT = "default"


class RegionModeEnum(str, Enum):
    """Where the pixels a transform is applied to come from."""

    full_frame = "full_frame"
    detections = "detections"


class NoRegionFallbackEnum(str, Enum):
    """What a frame is transformed as when the current frame has no region."""

    full_frame = "full_frame"
    untransformed = "untransformed"


class FramePrivacyConfigError(ValueError):
    """One or more frame privacy settings were rejected.

    Attributes:
        problems: Readable problem messages, one per rejected field
    """

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("; ".join(problems))


class FramePrivacyConfig(BaseModel):
    """The raw frame_privacy section, parsed without any rule of its own.

    Every rule lives in resolve_frame_privacy so that a rejection names the
    camera, the field and the allowed range instead of a pydantic location.
    """

    model_config = ConfigDict(extra="allow", protected_namespaces=())

    enabled: Any = Field(
        default=None,
        title="Enabled",
        description="Apply a privacy transform to this camera's output surfaces. Detection input and recordings stay untouched unless an extension switch is turned on.",
    )
    kind: Any = Field(
        default=None,
        title="Transform kind",
        description="Registered transform kind, such as blur, pixelize or silhouette.",
    )
    params: Any = Field(
        default=None,
        title="Transform parameters",
        description="Parameters declared by the selected transform kind. An undeclared parameter or an out of range value is rejected.",
    )
    surfaces: Any = Field(
        default=None,
        title="Output surfaces",
        description="Output surfaces the transform applies to. A mapping lists exactly the surfaces in scope, and a surface it leaves out is left exactly as it is today. When no mapping is set, every output surface is in scope.",
    )
    extend_to_recording: Any = Field(
        default=None,
        title="Extend to recordings",
        description="Also transform newly recorded media. Recordings that already exist are never rewritten.",
    )
    extend_to_detection: Any = Field(
        default=None,
        title="Extend to detection input",
        description="Also transform the frames handed to motion and object detection. This changes what the detector sees.",
    )
    max_fps: Any = Field(
        default=None,
        title="Transform frame rate cap",
        description="Highest transform frame rate for this camera. A continuous surface reuses the most recent transformed frame instead of recomputing, and a single on demand frame is always transformed.",
    )
    regions: Any = Field(
        default=None,
        title="Regions",
        description="Where the transform is applied: the whole frame, or the regions the current frame's detections give.",
    )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        """Publish the typed schema so the generic config form can render the section.

        Validation stays in resolve_frame_privacy; this only describes the
        section's shape, ranges and defaults to anything that reads the
        generated JSON schema.
        """
        schema = _inline_schema_defs(_FramePrivacySchema.model_json_schema())

        # Publish the loading model's own description so that only the shape,
        # ranges and defaults of the section change.
        if cls.__doc__:
            schema["description"] = cleandoc(cls.__doc__)

        return schema


def _inline_schema_defs(schema: JsonSchemaValue) -> JsonSchemaValue:
    """Resolve every local definition reference of a JSON schema.

    A custom __get_pydantic_json_schema__ hook has to return a
    self-contained schema, because pydantic cannot resolve a reference to a
    definition it does not know about. Keys next to a reference, such as a
    field's own title, description or default, win over the definition.
    """
    defs = schema.get("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, list):
            return [resolve(item) for item in node]

        if not isinstance(node, dict):
            return node

        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            target = resolve(defs[ref.removeprefix("#/$defs/")])
            siblings = {
                key: resolve(value)
                for key, value in node.items()
                if key not in ("$ref", "$defs")
            }
            return {**target, **siblings}

        return {key: resolve(value) for key, value in node.items() if key != "$defs"}

    return resolve(schema)


def _typed_field(name: str, **kwargs: Any) -> Any:
    """Build a typed schema field that reuses the loading model's own copy."""
    source = FramePrivacyConfig.model_fields[name]
    return Field(title=source.title, description=source.description, **kwargs)


class _FramePrivacySurfacesSchema(BaseModel):
    """Typed schema of the output surfaces mapping, one switch per surface."""

    model_config = ConfigDict(extra="forbid")

    preview: bool = Field(
        default=True,
        title="Live preview",
        description="The live preview and the single frame endpoints (latest.jpg, the image stream and the grid snapshot).",
    )
    export: bool = Field(
        default=True,
        title="Export",
        description="Export clips and the export thumbnail.",
    )
    share: bool = Field(
        default=True,
        title="Share",
        description="The clips this system shares, which are the export clips.",
    )
    vision_model_input: bool = Field(
        default=True,
        title="Images sent to vision models",
        description="The images handed to a vision model (review descriptions, object descriptions, live monitoring and chat).",
    )


class _FramePrivacyRegionsSchema(BaseModel):
    """Typed schema of the regions section."""

    model_config = ConfigDict(extra="forbid")

    mode: RegionModeEnum = Field(
        default=RegionModeEnum.full_frame,
        title="Region mode",
        description="Whether the transform covers the whole frame, or only the regions the current frame's detections give.",
    )
    categories: list[str] = Field(
        default=list(DEFAULT_REGION_CATEGORIES),
        title="Region labels",
        description="Detection labels whose boxes become regions. Only used when the region mode is detections.",
    )
    padding: int = Field(
        default=DEFAULT_REGION_PADDING,
        ge=0,
        le=REGION_PADDING_MAXIMUM,
        title="Region padding (pixels)",
        description="Number of pixels every region grows by on each side.",
    )
    no_region_fallback: NoRegionFallbackEnum = Field(
        default=NoRegionFallbackEnum.full_frame,
        title="Fallback when the frame has no region",
        description="What a frame is transformed as when the current frame has no region.",
    )


class _FramePrivacySchema(BaseModel):
    """Typed schema of the frame_privacy section.

    This model is never used to load a section: the loading model above stays
    permissive so that the resolver can report every rejected field with the
    camera name and the allowed range. Defaults and ranges come from the same
    constants the resolver uses.
    """

    model_config = ConfigDict(title="FramePrivacyConfig")

    enabled: bool = _typed_field("enabled", default=False)
    kind: str = _typed_field("kind", default=DEFAULT_KIND)
    params: dict[str, float] = _typed_field("params", default={})
    surfaces: _FramePrivacySurfacesSchema = _typed_field(
        "surfaces", default=_FramePrivacySurfacesSchema()
    )
    extend_to_recording: bool = _typed_field("extend_to_recording", default=False)
    extend_to_detection: bool = _typed_field("extend_to_detection", default=False)
    max_fps: float = _typed_field(
        "max_fps",
        default=DEFAULT_MAX_FPS,
        ge=MAX_FPS_MINIMUM,
        le=MAX_FPS_MAXIMUM,
    )
    regions: _FramePrivacyRegionsSchema = _typed_field(
        "regions", default=_FramePrivacyRegionsSchema()
    )


@dataclass(frozen=True)
class FramePrivacySettings:
    """The resolved settings of one camera, with the source of every value.

    Attributes:
        enabled: Whether any transform is applied at all
        kind: Registered transform kind name
        params: Effective parameters of the selected kind
        surfaces: Selected output surfaces, keyed by surface name
        extend_to_recording: Whether newly recorded media is transformed
        extend_to_detection: Whether detection input is transformed
        max_fps: Transform frame rate cap for this camera
        region_mode: Whether the whole frame or detection regions are used
        region_categories: Labels whose boxes become regions
        region_padding: Pixels each region box is grown by
        no_region_fallback: What happens when the frame has no region
        sources: Where each effective value came from
    """

    enabled: bool = False
    kind: str = DEFAULT_KIND
    params: Mapping[str, float] = field(default_factory=dict)
    surfaces: Mapping[str, bool] = field(default_factory=dict)
    extend_to_recording: bool = False
    extend_to_detection: bool = False
    max_fps: float = DEFAULT_MAX_FPS
    region_mode: RegionModeEnum = RegionModeEnum.full_frame
    region_categories: tuple[str, ...] = DEFAULT_REGION_CATEGORIES
    region_padding: int = DEFAULT_REGION_PADDING
    no_region_fallback: NoRegionFallbackEnum = NoRegionFallbackEnum.full_frame
    sources: Mapping[str, str] = field(default_factory=dict)

    def surface_selected(self, surface: str) -> bool:
        """Whether this output surface is selected, regardless of enabled."""
        return bool(self.surfaces.get(surface, False))

    def applies_to(self, surface: str) -> bool:
        """Whether the transform has to be applied to this path.

        Args:
            surface: An output surface, or one of the two extension paths

        Returns:
            Whether the transform is selected and enabled for the path
        """
        if surface == RECORDING_SURFACE:
            return self.records_transformed()

        if surface == DETECTION_INPUT_SURFACE:
            return self.detection_transformed()

        return self.enabled and self.surface_selected(surface)

    def records_transformed(self) -> bool:
        """Whether newly recorded media is transformed."""
        return self.enabled and self.extend_to_recording

    def detection_transformed(self) -> bool:
        """Whether detection input is transformed."""
        return self.enabled and self.extend_to_detection

    def _to_effective_dict(self) -> dict[str, Any]:
        """Return the effective settings as plain data, without the sources."""
        return {
            "enabled": self.enabled,
            "kind": self.kind,
            "params": dict(self.params),
            "surfaces": {
                name: bool(self.surfaces.get(name, False))
                for name in FRAME_PRIVACY_SURFACES
            },
            "extend_to_recording": self.extend_to_recording,
            "extend_to_detection": self.extend_to_detection,
            "max_fps": self.max_fps,
            "regions": {
                "mode": self.region_mode.value,
                "categories": list(self.region_categories),
                "padding": self.region_padding,
                "no_region_fallback": self.no_region_fallback.value,
            },
        }

    def to_status_dict(self) -> dict[str, Any]:
        """Return the settings as plain data for the status response.

        The result holds the kind, the scope, the parameters, the frame rate
        cap and the source of every value. It never holds a credential or an
        absolute host path.
        """
        return {**self._to_effective_dict(), "sources": dict(self.sources)}

    def to_config_dict(self) -> dict[str, Any]:
        """Return the settings as the config section a camera could write.

        The result holds the same keys as the status response without the
        source of every value, so a config form can show the effective values
        of a section that falls back field by field to a global default.
        """
        return self._to_effective_dict()


def default_settings() -> FramePrivacySettings:
    """Return the settings of a camera that configures no transform."""
    return FramePrivacySettings(
        params=get_kind(DEFAULT_KIND).defaults() if get_kind(DEFAULT_KIND) else {},
        surfaces={name: True for name in FRAME_PRIVACY_SURFACES},
        sources={},
    )


def region_category_availability(
    categories: Iterable[str], tracked_labels: Iterable[str]
) -> tuple[list[str], list[str]]:
    """Return the labels that can become regions and the categories that cannot.

    A region comes from a tracked object box or from an attribute box the
    detector attached to a tracked object. The detector drops every label a
    camera does not track, so a label that is not tracked can never produce a
    region, whatever the model would output.

    Args:
        categories: The configured region labels
        tracked_labels: The labels the camera tracks

    Returns:
        The sorted tracked labels, and the sorted configured categories that
        are not tracked
    """
    tracked = {str(label) for label in tracked_labels}
    unavailable = {str(category) for category in categories} - tracked
    return sorted(tracked), sorted(unavailable)


def _section_label(camera: str | None) -> str:
    return f"camera '{camera}'" if camera else "the global frame_privacy section"


def _is_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float))


def _is_whole_number(value: Any) -> bool:
    return _is_number(value) and float(value) == int(float(value))


def _lookup(section: Mapping[str, Any] | None, path: str) -> tuple[bool, Any]:
    """Return whether a dotted path is set in a raw section, and its value."""
    if not isinstance(section, Mapping):
        return False, None

    current: Any = section

    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return False, None

        current = current[part]

    return True, current


def _effective(
    path: str,
    camera_section: Mapping[str, Any] | None,
    global_section: Mapping[str, Any] | None,
    default: Any,
) -> tuple[Any, str]:
    camera_set, camera_value = _lookup(camera_section, path)

    if camera_set:
        return camera_value, _SOURCE_CAMERA

    global_set, global_value = _lookup(global_section, path)

    if global_set:
        return global_value, _SOURCE_GLOBAL

    return default, _SOURCE_DEFAULT


def _check_unknown_fields(
    section: Mapping[str, Any],
    label: str,
    problems: list[str],
) -> None:
    for key in section:
        if key not in _KNOWN_TOP_LEVEL_FIELDS:
            problems.append(
                f"frame_privacy for {label}: unknown field '{key}'; "
                f"valid fields: {', '.join(_KNOWN_TOP_LEVEL_FIELDS)}"
            )

    surfaces = section.get("surfaces")

    if isinstance(surfaces, Mapping):
        for key in surfaces:
            if key not in FRAME_PRIVACY_SURFACES:
                problems.append(
                    f"frame_privacy for {label}: unknown output surface '{key}'; "
                    f"valid surfaces: {', '.join(FRAME_PRIVACY_SURFACES)}"
                )

    regions = section.get("regions")

    if isinstance(regions, Mapping):
        for key in regions:
            if key not in _KNOWN_REGION_FIELDS:
                problems.append(
                    f"frame_privacy for {label}: unknown regions field '{key}'; "
                    f"valid fields: {', '.join(_KNOWN_REGION_FIELDS)}"
                )


def _check_section_types(
    section: Mapping[str, Any],
    label: str,
    problems: list[str],
) -> None:
    """Reject a wrong type or an out of range value that does not need a kind."""

    def reject(path: str, expected: str, value: Any) -> None:
        problems.append(
            f"frame_privacy for {label}: {path} must be {expected} (got {value!r})"
        )

    if "enabled" in section and not isinstance(section["enabled"], bool):
        reject("enabled", "true or false", section["enabled"])

    for switch in FRAME_PRIVACY_EXTENSIONS:
        if switch in section and not isinstance(section[switch], bool):
            reject(switch, "true or false", section[switch])

    if "kind" in section and not isinstance(section["kind"], str):
        reject("kind", "a transform kind name", section["kind"])

    if "params" in section and not isinstance(section["params"], Mapping):
        reject("params", "a mapping of parameter names to values", section["params"])

    surfaces = section.get("surfaces")

    if "surfaces" in section:
        if not isinstance(surfaces, Mapping):
            reject("surfaces", "a mapping of surface names to true or false", surfaces)
        else:
            for key, value in surfaces.items():
                if key in FRAME_PRIVACY_SURFACES and not isinstance(value, bool):
                    reject(f"surfaces.{key}", "true or false", value)

    if "max_fps" in section:
        value = section["max_fps"]

        if not _is_number(value):
            reject("max_fps", "a number", value)
        elif not MAX_FPS_MINIMUM <= float(value) <= MAX_FPS_MAXIMUM:
            problems.append(
                f"frame_privacy for {label}: max_fps must be between "
                f"{MAX_FPS_MINIMUM} and {MAX_FPS_MAXIMUM} (got {value!r})"
            )

    regions = section.get("regions")

    if "regions" in section:
        if not isinstance(regions, Mapping):
            reject("regions", "a mapping of region settings", regions)
        else:
            _check_region_types(regions, label, problems)


def _check_region_types(
    regions: Mapping[str, Any],
    label: str,
    problems: list[str],
) -> None:
    def reject(path: str, expected: str, value: Any) -> None:
        problems.append(
            f"frame_privacy for {label}: {path} must be {expected} (got {value!r})"
        )

    if "mode" in regions:
        mode = regions["mode"]
        valid = ", ".join(item.value for item in RegionModeEnum)

        if not isinstance(mode, str) or mode not in {
            item.value for item in RegionModeEnum
        }:
            problems.append(
                f"frame_privacy for {label}: regions.mode must be one of {valid} "
                f"(got {mode!r})"
            )

    if "no_region_fallback" in regions:
        fallback = regions["no_region_fallback"]
        valid = ", ".join(item.value for item in NoRegionFallbackEnum)

        if not isinstance(fallback, str) or fallback not in {
            item.value for item in NoRegionFallbackEnum
        }:
            problems.append(
                f"frame_privacy for {label}: regions.no_region_fallback must be one "
                f"of {valid} (got {fallback!r})"
            )

    if "categories" in regions:
        categories = regions["categories"]

        if not isinstance(categories, (list, tuple)) or not all(
            isinstance(item, str) and item for item in categories
        ):
            reject("regions.categories", "a list of label names", categories)

    if "padding" in regions:
        padding = regions["padding"]

        if not _is_whole_number(padding):
            reject("regions.padding", "a whole number of pixels", padding)
        elif not 0 <= int(float(padding)) <= REGION_PADDING_MAXIMUM:
            problems.append(
                f"frame_privacy for {label}: regions.padding must be between 0 and "
                f"{REGION_PADDING_MAXIMUM} (got {padding!r})"
            )


def _check_kind_registered(
    section: Mapping[str, Any] | None,
    label: str,
    problems: list[str],
) -> None:
    if not isinstance(section, Mapping) or "kind" not in section:
        return

    kind_name = section["kind"]

    if not isinstance(kind_name, str):
        return

    if get_kind(kind_name) is None:
        problems.append(
            f"frame_privacy for {label}: kind '{kind_name}' is not a registered "
            f"transform kind; registered kinds: {', '.join(known_kind_names())}"
        )


def _resolve_params(
    kind_name: str,
    raw_params: Any,
    params_source: str,
    label: str,
    problems: list[str],
    sources: dict[str, str],
) -> dict[str, float]:
    """Return the effective parameters, rejecting anything the kind rejects.

    The params section is resolved as a whole: a camera section replaces the
    global section instead of being merged key by key, so a parameter that only
    the global section declares falls back to the default of the kind.
    """
    spec = get_kind(kind_name)

    if spec is None:
        return {}

    params: dict[str, float] = spec.defaults()
    declared = spec.param_names()

    for name in declared:
        sources[f"params.{name}"] = _SOURCE_DEFAULT

    if not isinstance(raw_params, Mapping):
        return params

    for name, value in raw_params.items():
        param_spec = spec.param(str(name))

        if param_spec is None:
            problems.append(
                f"frame_privacy for {label}: kind '{kind_name}' does not support "
                f"parameter '{name}'; supported parameters: "
                f"{', '.join(declared) or 'none'}"
            )
            continue

        try:
            numeric = param_spec.coerce(value)
        except (TypeError, ValueError) as err:
            problems.append(
                f"frame_privacy for {label}: params.{name} {err} "
                f"(allowed range: {param_spec.describe_range()})"
            )
            continue

        if not param_spec.minimum <= numeric <= param_spec.maximum:
            problems.append(
                f"frame_privacy for {label}: params.{name} must be between "
                f"{param_spec.minimum} and {param_spec.maximum} (got {value!r})"
            )
            continue

        params[param_spec.name] = numeric
        sources[f"params.{param_spec.name}"] = params_source

    return params


def resolve_frame_privacy(
    camera: str | None,
    camera_section: Any,
    global_section: Any,
) -> FramePrivacySettings:
    """Validate and resolve the settings that apply to one camera.

    Args:
        camera: Camera name, or None to validate only the global section
        camera_section: Raw frame_privacy section of the camera, if any
        global_section: Raw global frame_privacy section, if any

    Returns:
        The resolved settings, with the source of every value

    Raises:
        FramePrivacyConfigError: Any field of either section is rejected. The
            camera's section is rejected as a whole, so a partly valid section
            never takes effect.
    """
    problems: list[str] = []
    camera_raw = camera_section if isinstance(camera_section, Mapping) else None
    global_raw = global_section if isinstance(global_section, Mapping) else None

    if camera_section is not None and camera_raw is None:
        problems.append(
            f"frame_privacy for {_section_label(camera)}: the section must be a "
            "mapping of settings"
        )

    if global_section is not None and global_raw is None:
        problems.append(
            "frame_privacy: the global section must be a mapping of settings"
        )

    for raw, label in (
        (global_raw, _section_label(None)),
        (camera_raw, _section_label(camera)),
    ):
        if raw is None:
            continue

        _check_unknown_fields(raw, label, problems)
        _check_section_types(raw, label, problems)
        _check_kind_registered(raw, label, problems)

    if problems:
        raise FramePrivacyConfigError(problems)

    sources: dict[str, str] = {}
    label = _section_label(camera)

    enabled_value, enabled_source = _effective("enabled", camera_raw, global_raw, False)
    kind_value, kind_source = _effective("kind", camera_raw, global_raw, DEFAULT_KIND)
    params_value, params_source = _effective("params", camera_raw, global_raw, None)
    max_fps_value, max_fps_source = _effective(
        "max_fps", camera_raw, global_raw, DEFAULT_MAX_FPS
    )

    sources["enabled"] = enabled_source
    sources["kind"] = kind_source
    sources["max_fps"] = max_fps_source

    surfaces_value, surfaces_source = _effective(
        "surfaces", camera_raw, global_raw, None
    )
    surfaces: dict[str, bool] = {}

    if surfaces_value is None:
        # no section selects surfaces, so every output surface is in scope
        for surface in FRAME_PRIVACY_SURFACES:
            surfaces[surface] = True
            sources[f"surfaces.{surface}"] = _SOURCE_DEFAULT
    else:
        # an explicit selection holds exactly the surfaces it lists, and a
        # surface it leaves out stays as it is today
        selected = surfaces_value if isinstance(surfaces_value, Mapping) else {}

        for surface in FRAME_PRIVACY_SURFACES:
            surfaces[surface] = bool(selected.get(surface, False))
            sources[f"surfaces.{surface}"] = surfaces_source

    extension_values: dict[str, bool] = {}

    for switch in FRAME_PRIVACY_EXTENSIONS:
        value, source = _effective(switch, camera_raw, global_raw, False)
        extension_values[switch] = bool(value)
        sources[switch] = source

    mode_value, mode_source = _effective(
        "regions.mode", camera_raw, global_raw, RegionModeEnum.full_frame.value
    )
    categories_value, categories_source = _effective(
        "regions.categories", camera_raw, global_raw, DEFAULT_REGION_CATEGORIES
    )
    padding_value, padding_source = _effective(
        "regions.padding", camera_raw, global_raw, DEFAULT_REGION_PADDING
    )
    fallback_value, fallback_source = _effective(
        "regions.no_region_fallback",
        camera_raw,
        global_raw,
        NoRegionFallbackEnum.full_frame.value,
    )

    sources["regions.mode"] = mode_source
    sources["regions.categories"] = categories_source
    sources["regions.padding"] = padding_source
    sources["regions.no_region_fallback"] = fallback_source

    params = _resolve_params(
        str(kind_value),
        params_value,
        params_source,
        label,
        problems,
        sources,
    )

    if problems:
        raise FramePrivacyConfigError(problems)

    return FramePrivacySettings(
        enabled=bool(enabled_value),
        kind=str(kind_value),
        params=params,
        surfaces=surfaces,
        extend_to_recording=extension_values["extend_to_recording"],
        extend_to_detection=extension_values["extend_to_detection"],
        max_fps=float(max_fps_value),
        region_mode=RegionModeEnum(mode_value),
        region_categories=tuple(str(item) for item in categories_value),
        region_padding=int(float(padding_value)),
        no_region_fallback=NoRegionFallbackEnum(fallback_value),
        sources=sources,
    )


def apply_effective_frame_privacy(
    config: dict[str, Any], config_obj: FrigateConfig
) -> None:
    """Replace the frame privacy sections of a serialized config with effective values.

    A serialized configuration holds the raw sections the global default and a
    camera were merged from, which is not what the resolver produces. A reader
    of the serialized configuration, such as the settings form, needs the
    values that actually apply, without the source of every value.

    Args:
        config: A serialized configuration, modified in place
        config_obj: The configuration the serialization was taken from
    """
    global_raw = config_obj.frame_privacy.model_dump(exclude_unset=True)
    config["frame_privacy"] = resolve_frame_privacy(
        None, None, global_raw
    ).to_config_dict()

    cameras = config.get("cameras")

    if not isinstance(cameras, dict):
        return

    for camera_name, camera in config_obj.cameras.items():
        camera_dict = cameras.get(camera_name)

        if isinstance(camera_dict, dict):
            camera_dict["frame_privacy"] = camera.get_frame_privacy().to_config_dict()


def kind_choices_for_status() -> list[dict[str, object]]:
    """Return every registered kind, for the settings UI and the status API."""
    return kind_choices()
