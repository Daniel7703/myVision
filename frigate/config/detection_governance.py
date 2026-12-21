"""Configuration for detection pipeline frame rate governance."""

from dataclasses import dataclass
from enum import Enum
from typing import Any

from pydantic import Field

from .base import FrigateBaseModel


class DetectionFpsTierEnum(str, Enum):
    """Named detection fps tiers."""

    eco = "eco"
    standard = "standard"
    high = "high"
    maximum = "maximum"


# The detection fps each named tier resolves to
DETECTION_FPS_TIER_VALUES: dict[DetectionFpsTierEnum, int] = {
    DetectionFpsTierEnum.eco: 2,
    DetectionFpsTierEnum.standard: 5,
    DetectionFpsTierEnum.high: 8,
    DetectionFpsTierEnum.maximum: 10,
}

# Highest detection fps a camera may run at while governance is enabled,
# unless the cap is raised. This matches the existing recommendation to keep
# detect fps at 10 or lower.
DEFAULT_DETECTION_FPS_CAP = 10

# Message for every detect fps value that is not a positive number
FPS_MUST_BE_POSITIVE = "detect fps must be a positive number"


class DetectGovernanceConfig(FrigateBaseModel):
    """Frame rate governance for the detection pipeline."""

    enabled: bool = Field(
        default=False,
        title="Enable detection governance",
        description="Enable detection frame rate governance. While disabled, cameras run at their configured detect fps, no governance frame drops are counted, and the tier and cap are not applied.",
    )
    tier: DetectionFpsTierEnum | None = Field(
        default=None,
        title="Detection fps tier",
        description="Named detection fps tier. The effective detect fps of a camera that selects a tier equals the fps of that tier. Leave empty to keep the configured detect fps.",
    )
    max_fps: int = Field(
        default=DEFAULT_DETECTION_FPS_CAP,
        title="Detection fps hard cap",
        description="Highest detect fps a camera may run at. An effective detect fps above the cap is rejected when the config is validated and is never clamped silently. A camera override can only lower this cap.",
        ge=1,
    )


@dataclass(frozen=True)
class DetectionGovernanceResolution:
    """The governance values that apply to one camera."""

    enabled: bool
    tier: DetectionFpsTierEnum | None
    max_fps: int
    fps: int


def detection_fps_tier_choices() -> list[dict[str, str | int]]:
    """Return every defined tier with the detection fps it resolves to."""
    return [
        {"name": tier.value, "fps": fps}
        for tier, fps in DETECTION_FPS_TIER_VALUES.items()
    ]


def resolve_effective_detection_fps(
    configured_fps: int,
    governance: DetectGovernanceConfig,
) -> DetectionGovernanceResolution:
    """Resolve the effective detect fps for one camera.

    The resolution order is the selected tier first, then the configured
    detect fps. A tier only applies while governance is enabled.

    Args:
        configured_fps: The detect fps configured for the camera.
        governance: The governance settings that apply to the camera, with
            camera overrides already merged over the global settings.

    Returns:
        The resolved governance state for the camera.
    """
    fps = configured_fps

    if governance.enabled and governance.tier is not None:
        fps = DETECTION_FPS_TIER_VALUES[governance.tier]

    return DetectionGovernanceResolution(
        enabled=governance.enabled,
        tier=governance.tier,
        max_fps=governance.max_fps,
        fps=fps,
    )


def describe_cap_override_violation(
    subject: str, override_max_fps: int, global_max_fps: int
) -> str:
    """Describe a camera override that tries to raise the global hard cap.

    Args:
        subject: The camera or camera profile the override belongs to.
        override_max_fps: The cap requested by the override.
        global_max_fps: The global hard cap.

    Returns:
        A readable description of the violation.
    """
    return (
        f"{subject} sets detect.governance.max_fps to {override_max_fps}, which exceeds "
        f"the global hard cap of {global_max_fps}. The global hard cap cannot be raised "
        "by a camera override"
    )


def describe_fps_cap_violation(
    subject: str, resolution: DetectionGovernanceResolution
) -> str | None:
    """Describe an effective detect fps that exceeds the hard cap.

    Args:
        subject: The camera or camera profile the fps belongs to.
        resolution: The resolved governance state for the camera.

    Returns:
        A readable description of the violation, or None when the effective
        detect fps is within the cap or governance is disabled.
    """
    if not resolution.enabled or resolution.fps <= resolution.max_fps:
        return None

    if resolution.tier is not None:
        submitted = (
            f"detection tier '{resolution.tier.value}' resolves to {resolution.fps} fps"
        )
    else:
        submitted = f"detection fps {resolution.fps}"

    return f"{subject} {submitted}, which exceeds the hard cap of {resolution.max_fps}"


def validate_positive_fps(value: Any) -> Any:
    """Reject detect fps values that are not a positive number.

    Args:
        value: The raw detect fps value from the config.

    Returns:
        The value unchanged, so that Pydantic applies its own integer parsing.

    Raises:
        ValueError: If the value is not a positive number.
    """
    if isinstance(value, bool):
        raise ValueError(FPS_MUST_BE_POSITIVE)

    if isinstance(value, (int, float)):
        numeric = value
    elif isinstance(value, str):
        try:
            numeric = float(value)
        except ValueError:
            raise ValueError(FPS_MUST_BE_POSITIVE) from None
    else:
        raise ValueError(FPS_MUST_BE_POSITIVE)

    if not numeric > 0:
        raise ValueError(FPS_MUST_BE_POSITIVE)

    return value
