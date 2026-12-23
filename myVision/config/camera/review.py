from enum import Enum

from pydantic import Field, field_validator

from ..base import FrigateBaseModel

__all__ = [
    "ReviewConfig",
    "DetectionsConfig",
    "AlertsConfig",
    "FastTriageConfig",
    "ActivityContextEnum",
    "ImageSourceEnum",
    "ReviewFrameModeEnum",
    "ReviewResponseStyleEnum",
]


class ImageSourceEnum(str, Enum):
    """Image source options for GenAI Review."""

    preview = "preview"
    recordings = "recordings"


class ReviewFrameModeEnum(str, Enum):
    """How review frames are presented to the GenAI provider."""

    frames = "frames"
    annotated_frames = "annotated_frames"


class ReviewResponseStyleEnum(str, Enum):
    """Writing style presets for GenAI review descriptions."""

    default = "default"
    natural = "natural"
    concise = "concise"
    detailed = "detailed"


class ActivityContextEnum(str, Enum):
    """Built-in scene templates for GenAI review activity context."""

    residential_exterior = "residential_exterior"
    indoor_office = "indoor_office"
    indoor_home = "indoor_home"
    retail = "retail"
    parking_lot = "parking_lot"
    warehouse = "warehouse"
    subway_station = "subway_station"
    plaza = "plaza"
    road_traffic = "road_traffic"
    generic = "generic"


DEFAULT_ALERT_OBJECTS = ["person", "car"]


class AlertsConfig(FrigateBaseModel):
    """Configure alerts"""

    enabled: bool = Field(
        default=True,
        title="Enable alerts",
        description="Enable or disable alert generation for all cameras; can be overridden per-camera.",
    )

    labels: list[str] = Field(
        default=DEFAULT_ALERT_OBJECTS,
        title="Alert labels",
        description="List of object labels that qualify as alerts (for example: car, person).",
    )
    required_zones: str | list[str] = Field(
        default_factory=list,
        title="Required zones",
        description="Zones that an object must enter to be considered an alert; leave empty to allow any zone.",
    )

    enabled_in_config: bool | None = Field(
        default=None,
        title="Original alerts state",
        description="Tracks whether alerts were originally enabled in the static configuration.",
    )
    cutoff_time: int = Field(
        default=40,
        title="Alerts cutoff time",
        description="Seconds to wait after no alert-causing activity before cutting off an alert.",
    )

    @field_validator("required_zones", mode="before")
    @classmethod
    def validate_required_zones(cls, v):
        if isinstance(v, str) and "," not in v:
            return [v]

        return v


class DetectionsConfig(FrigateBaseModel):
    """Configure detections"""

    enabled: bool = Field(
        default=True,
        title="Enable detections",
        description="Enable or disable detection events for all cameras; can be overridden per-camera.",
    )

    labels: list[str] | None = Field(
        default=None,
        title="Detection labels",
        description="List of object labels that qualify as detection events.",
    )
    required_zones: str | list[str] = Field(
        default_factory=list,
        title="Required zones",
        description="Zones that an object must enter to be considered a detection; leave empty to allow any zone.",
    )
    cutoff_time: int = Field(
        default=30,
        title="Detections cutoff time",
        description="Seconds to wait after no detection-causing activity before cutting off a detection.",
    )

    enabled_in_config: bool | None = Field(
        default=None,
        title="Original detections state",
        description="Tracks whether detections were originally enabled in the static configuration.",
    )

    @field_validator("required_zones", mode="before")
    @classmethod
    def validate_required_zones(cls, v):
        if isinstance(v, str) and "," not in v:
            return [v]

        return v


class FastTriageConfig(FrigateBaseModel):
    """Early behavior triage for review items."""

    enabled: bool = Field(
        default=False,
        title="Enable fast behavior triage",
        description="Run an early, bounded GenAI behavior check while a review is still active.",
    )
    enabled_in_config: bool | None = Field(
        default=None,
        title="Original fast triage state",
        description="Tracks whether fast behavior triage was originally enabled in the static configuration.",
    )
    required_zones: str | list[str] = Field(
        default_factory=list,
        title="Fast triage zones",
        description="Zones that a person must enter to trigger fast behavior triage; leave empty to allow any zone.",
    )
    interval: int = Field(
        default=5,
        ge=1,
        le=3600,
        title="Fast triage interval",
        description="Minimum seconds between fast behavior triage starts for the same camera, including retries for a review. Range: 1-3600 seconds.",
    )
    max_attempts: int = Field(
        default=5,
        ge=1,
        le=20,
        title="Fast triage max attempts",
        description="Maximum number of fast behavior triage attempts per review, including the first attempt. Set to 1 to disable retries. Range: 1-20.",
    )
    model_timeout: int = Field(
        default=10,
        ge=1,
        le=60,
        title="Fast triage model timeout",
        description="Seconds allowed for a single fast behavior triage model request. Range: 1-60 seconds.",
    )
    notify: bool = Field(
        default=False,
        title="Fast triage review notifications",
        description="Send a notification when fast triage finds a dangerous behavior or phenomenon that needs review.",
    )
    prompt: str | None = Field(
        default=None,
        max_length=20000,
        title="Fast triage prompt",
        description=(
            "Custom prompt for fast triage. When set, it fully replaces the "
            "built-in prompt. Leave empty to use the built-in prompt."
        ),
    )

    @field_validator("prompt", mode="before")
    @classmethod
    def validate_prompt(cls, v):
        if isinstance(v, str):
            stripped = v.strip()
            return stripped or None

        return v

    @field_validator("required_zones", mode="before")
    @classmethod
    def validate_required_zones(cls, v):
        if isinstance(v, str):
            zones = [zone.strip() for zone in v.split(",") if zone.strip()]
            if not zones:
                raise ValueError("required_zones must contain a non-empty zone")

            return zones

        if isinstance(v, list):
            zones = []
            for zone in v:
                if not isinstance(zone, str) or not zone.strip():
                    raise ValueError(
                        "required_zones must contain only non-empty strings"
                    )

                zones.append(zone.strip())

            return zones

        return v


class GenAIReviewConfig(FrigateBaseModel):
    enabled: bool = Field(
        default=False,
        title="Enable GenAI descriptions",
        description="Enable or disable GenAI-generated descriptions and summaries for review items.",
    )
    fast_triage: FastTriageConfig = Field(
        default_factory=FastTriageConfig,
        title="Fast behavior triage",
        description="Early checks for dangerous behaviors or phenomena while a review is still active.",
    )
    alerts: bool = Field(
        default=True,
        title="Enable GenAI for alerts",
        description="Use GenAI to generate descriptions for alert items.",
    )
    detections: bool = Field(
        default=False,
        title="Enable GenAI for detections",
        description="Use GenAI to generate descriptions for detection items.",
    )
    image_source: ImageSourceEnum = Field(
        default=ImageSourceEnum.preview,
        title="Review image source",
        description="Source of images sent to GenAI ('preview' or 'recordings'); 'recordings' uses higher quality frames but more tokens.",
    )
    debug_save_thumbnails: bool = Field(
        default=False,
        title="Save thumbnails",
        description="Save thumbnails that are sent to the GenAI provider for debugging and review.",
    )
    enabled_in_config: bool | None = Field(
        default=None,
        title="Original GenAI state",
        description="Tracks whether GenAI review was originally enabled in the static configuration.",
    )
    preferred_language: str | None = Field(
        title="Preferred language",
        description="Preferred language to request from the GenAI provider for generated responses.",
        default=None,
    )
    frame_mode: ReviewFrameModeEnum = Field(
        default=ReviewFrameModeEnum.frames,
        title="Frame mode",
        description="How frames are presented to the model. 'frames' sends the prompt followed by the frames, which suits models that track a sequence well on their own. 'annotated_frames' labels each frame and interleaves notes derived from object tracking, which helps models that lose track of activity that repeats or reverses.",
    )
    response_style: ReviewResponseStyleEnum = Field(
        default=ReviewResponseStyleEnum.default,
        title="Response style",
        description="Writing style preset for generated review descriptions. Presets adjust the tone and level of detail of the user-facing title, summary, and scene description; 'default' leaves the built-in prompt unchanged.",
    )
    activity_context: ActivityContextEnum | str = Field(
        default=ActivityContextEnum.residential_exterior,
        title="Activity scene",
        description="Activity scene that describes typical activity for the camera. Select a built-in scene or one defined in custom activity scenes.",
    )
    activity_context_prompt: str | None = Field(
        default=None,
        title="Activity context prompt",
        description="Custom activity context text. When set, it takes precedence over the selected activity scene.",
    )
    additional_concerns: list[str] = Field(
        default=[],
        title="Additional concerns",
        description="A list of additional concerns or notes the GenAI should consider when evaluating activity on this camera.",
    )
    activity_context_templates: dict[str, str] = Field(
        default_factory=dict,
        title="Custom activity scenes",
        description="Custom activity scenes as a scene name to context prompt mapping. Built-in scene names take precedence over custom ones.",
    )

    @field_validator("activity_context", mode="before")
    @classmethod
    def coerce_activity_context_enum(cls, v):
        if isinstance(v, str):
            try:
                return ActivityContextEnum(v)
            except ValueError:
                return v
        return v


class ReviewConfig(FrigateBaseModel):
    alerts: AlertsConfig = Field(
        default_factory=AlertsConfig,
        title="Alerts config",
        description="Settings for which tracked objects generate alerts and how alerts are retained.",
    )
    detections: DetectionsConfig = Field(
        default_factory=DetectionsConfig,
        title="Detections config",
        description="Settings for which tracked objects generate detections (non-alert) and how detections are retained.",
    )
    genai: GenAIReviewConfig = Field(
        default_factory=GenAIReviewConfig,
        title="GenAI config",
        description="Controls use of generative AI for producing descriptions and summaries of review items.",
    )
