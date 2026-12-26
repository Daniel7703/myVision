from enum import Enum

from pydantic import Field, field_validator, model_validator

from .base import FrigateBaseModel

__all__ = [
    "AssetRetentionOverridesConfig",
    "CapacityAlertThresholdsConfig",
    "CameraPlacementConfig",
    "CapacityBudgetConfig",
    "DeploymentConfig",
    "DeploymentMediaAccessConfig",
    "DeploymentModeEnum",
    "DEFAULT_EDGE_AGENT_IMAGE",
    "LEGACY_EDGE_AGENT_IMAGE",
    "EdgeNodeConfig",
    "EdgeNodeDeploymentConfig",
    "MediaAccessModeEnum",
    "RetentionAssetCategory",
    "RetentionPolicyConfig",
    "RetentionTemplateEnum",
    "SiteConfig",
    "SiteSemanticSearchConfig",
]


class DeploymentModeEnum(str, Enum):
    all_in_one = "all-in-one"
    control_plane = "control-plane"
    edge_agent = "edge-agent"


class MediaAccessModeEnum(str, Enum):
    """Media access delivery mode selected from deployment network conditions."""

    direct_signed = "direct-signed"
    tunnel_gateway = "tunnel-gateway"


class DeploymentMediaAccessConfig(FrigateBaseModel):
    """Media access mode and adapter settings for edge media delivery."""

    mode: MediaAccessModeEnum = Field(
        default=MediaAccessModeEnum.direct_signed,
        title="Media access mode",
        description="Media delivery mode selected from network conditions: direct-signed or tunnel-gateway.",
    )
    signing_key: str | None = Field(
        default=None,
        title="Media signing key",
        description="Shared HMAC key used to sign direct edge media URLs or gateway tokens.",
    )
    public_base_url: str | None = Field(
        default=None,
        title="Public media base URL",
        description="Public edge media origin used for direct signed media URLs when different from the local edge URI.",
    )
    gateway_url: str | None = Field(
        default=None,
        title="Media gateway URL",
        description="Controlled tunnel or gateway endpoint used for tunnel-gateway media access.",
    )
    gateway_token: str | None = Field(
        default=None,
        title="Media gateway token",
        description="Shared secret used to sign controlled media gateway requests.",
    )
    grant_ttl_seconds: int = Field(
        default=300,
        ge=1,
        title="Media grant TTL",
        description="Short-lived media playback grant lifetime in seconds.",
    )

    @model_validator(mode="after")
    def validate_media_access(self) -> "DeploymentMediaAccessConfig":
        if self.mode == MediaAccessModeEnum.tunnel_gateway and (
            self.gateway_url is None or not self.gateway_url.strip()
        ):
            raise ValueError(
                "gateway_url is required when media access mode is tunnel-gateway"
            )
        return self


class DeploymentConfig(FrigateBaseModel):
    mode: DeploymentModeEnum = Field(
        default=DeploymentModeEnum.all_in_one,
        title="Deployment mode",
        description="Run mode for this process group: single-node all-in-one, control plane, or edge agent.",
    )
    node_id: str | None = Field(
        default=None,
        title="Local edge node identifier",
        description="Stable edge node identifier used when this process runs as an edge agent.",
    )
    control_plane_url: str | None = Field(
        default=None,
        title="Control plane URL",
        description="Control plane endpoint used by an edge agent to establish its outbound connection.",
    )
    media_access: DeploymentMediaAccessConfig = Field(
        default_factory=DeploymentMediaAccessConfig,
        title="Media access",
        description="Media access delivery mode and adapter settings selected from the deployment network conditions.",
    )


class RetentionTemplateEnum(str, Enum):
    standard_30 = "30d"
    government_90 = "90d"
    high_sensitivity_180 = "180d"
    custom = "custom"


class RetentionAssetCategory(str, Enum):
    """Asset categories with independently configurable retention periods."""

    recordings = "recordings"
    event_clips = "event_clips"
    event_metadata = "event_metadata"
    thumbnails = "thumbnails"
    semantic_vectors = "semantic_vectors"


class AssetRetentionOverridesConfig(FrigateBaseModel):
    """Per-asset-category retention overrides in days."""

    recordings: int | None = Field(
        default=None,
        ge=1,
        title="Recording retention days",
        description="Optional retention period override in days for continuous recordings.",
    )
    event_clips: int | None = Field(
        default=None,
        ge=1,
        title="Event clip retention days",
        description="Optional retention period override in days for event clips.",
    )
    event_metadata: int | None = Field(
        default=None,
        ge=1,
        title="Event metadata retention days",
        description="Optional retention period override in days for event metadata.",
    )
    thumbnails: int | None = Field(
        default=None,
        ge=1,
        title="Thumbnail retention days",
        description="Optional retention period override in days for event thumbnails and snapshots.",
    )
    semantic_vectors: int | None = Field(
        default=None,
        ge=1,
        title="Semantic vector retention days",
        description="Optional retention period override in days for semantic search vectors.",
    )


class RetentionPolicyConfig(FrigateBaseModel):
    template: RetentionTemplateEnum = Field(
        default=RetentionTemplateEnum.government_90,
        title="Retention template",
        description="Retention preset for event media and derived data: 30d, 90d, 180d, or custom.",
    )
    retention_days: int | None = Field(
        default=None,
        ge=1,
        title="Explicit retention days",
        description="Optional explicit retention period in days. Required when the template is custom and overrides the template value otherwise.",
    )
    asset_overrides: AssetRetentionOverridesConfig = Field(
        default_factory=AssetRetentionOverridesConfig,
        title="Asset category retention overrides",
        description="Optional per-asset-category retention overrides in days that take precedence over the template or explicit retention days.",
    )

    @model_validator(mode="after")
    def validate_custom_retention(self) -> "RetentionPolicyConfig":
        if (
            self.template == RetentionTemplateEnum.custom
            and self.retention_days is None
        ):
            raise ValueError(
                "retention_days is required when retention template is custom"
            )
        return self

    def resolved_days(self) -> int:
        """Return the explicit retention days or the selected template value."""
        if self.retention_days is not None:
            return self.retention_days
        template_days = {
            RetentionTemplateEnum.standard_30: 30,
            RetentionTemplateEnum.government_90: 90,
            RetentionTemplateEnum.high_sensitivity_180: 180,
        }
        return template_days[self.template]

    def resolved_asset_days(self, category: RetentionAssetCategory) -> int:
        """Return effective retention days for one asset category."""
        override = getattr(self.asset_overrides, category.value, None)
        if override is not None:
            return override
        return self.resolved_days()

    def resolved_assets(self) -> dict[RetentionAssetCategory, int]:
        """Return effective retention days for every asset category."""
        return {
            category: self.resolved_asset_days(category)
            for category in RetentionAssetCategory
        }


class CapacityBudgetConfig(FrigateBaseModel):
    max_cameras: int | None = Field(
        default=None,
        ge=0,
        title="Maximum cameras",
        description="Maximum number of cameras assigned to this scope.",
    )
    max_event_rate: float | None = Field(
        default=None,
        ge=0,
        title="Maximum event rate",
        description="Maximum sustained event rate per second for this scope.",
    )
    max_embedding_rate: float | None = Field(
        default=None,
        ge=0,
        title="Maximum embedding rate",
        description="Maximum sustained embedding throughput per second for this scope.",
    )
    max_storage_bytes: int | None = Field(
        default=None,
        ge=0,
        title="Maximum storage bytes",
        description="Maximum storage budget in bytes for recordings, snapshots, and local metadata.",
    )
    max_accelerator_slots: int | None = Field(
        default=None,
        ge=0,
        title="Maximum accelerator slots",
        description="Maximum concurrent GPU or NPU task slots for detection and embedding.",
    )
    reserved_ratio: float = Field(
        default=0.3,
        ge=0.0,
        lt=1.0,
        title="Reserved capacity ratio",
        description="Fraction of each capacity dimension kept free as headroom for failover and bursts.",
    )


class CapacityAlertThresholdsConfig(FrigateBaseModel):
    """Optional thresholds for queryable capacity and retention alerts."""

    event_rate: float | None = Field(
        default=None,
        ge=0.0,
        title="Event rate alert threshold",
        description="Sustained event rate per second that triggers a capacity alert when exceeded.",
    )
    capacity_ratio: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        title="Capacity ratio alert threshold",
        description="Maximum usage to capacity ratio from 0 to 1 that triggers an alert when exceeded.",
    )
    embedding_latency_ms: float | None = Field(
        default=None,
        ge=0.0,
        title="Embedding latency alert threshold",
        description="Embedding queue latency in milliseconds that triggers an alert when exceeded.",
    )
    retention_warning_days: int | None = Field(
        default=None,
        ge=1,
        title="Retention warning days",
        description="Estimated retention days below which a retention alert is raised.",
    )


class SiteSemanticSearchConfig(FrigateBaseModel):
    enabled: bool | None = Field(
        default=None,
        title="Enable semantic search for site",
        description="Optional site-level override. Unset inherits the global semantic search setting.",
    )


class CameraPlacementConfig(FrigateBaseModel):
    """Optional node affinity and capability constraints for a camera."""

    required_node_id: str | None = Field(
        default=None,
        title="Required node",
        description="Optional hard node affinity. The camera is only placed on this edge node when it satisfies all eligibility and capacity constraints.",
    )
    preferred_node_id: str | None = Field(
        default=None,
        title="Preferred node",
        description="Optional soft node affinity. The scheduler prefers this edge node and falls back to another eligible node when it cannot accept the camera.",
    )
    required_capabilities: list[str] = Field(
        default_factory=list,
        title="Required capabilities",
        description="Optional capability labels an edge node must provide, such as gpu or npu, in addition to the camera site constraints.",
    )

    @field_validator("required_node_id", "preferred_node_id")
    @classmethod
    def validate_node_identifier(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if (
            not value
            or value.strip() != value
            or any(char.isspace() for char in value)
            or value in {".", ".."}
            or "/" in value
            or "\\" in value
        ):
            raise ValueError(
                "node identifier must be a non-empty identifier without whitespace or path separators"
            )
        return value

    @field_validator("required_capabilities")
    @classmethod
    def validate_required_capabilities(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for item in value:
            label = item.strip()
            if not label:
                raise ValueError("capability labels must not be empty")
            if len(label) > 64:
                raise ValueError("capability labels must be at most 64 characters")
            if label not in seen:
                seen.add(label)
                normalized.append(label)
        return normalized

    @model_validator(mode="after")
    def validate_affinity_conflict(self) -> "CameraPlacementConfig":
        if (
            self.required_node_id is not None
            and self.preferred_node_id is not None
            and self.required_node_id != self.preferred_node_id
        ):
            raise ValueError(
                "required_node_id and preferred_node_id must not differ when both are set"
            )
        return self


class SiteConfig(FrigateBaseModel):
    name: str | None = Field(
        default=None,
        title="Site display name",
        description="Optional human-readable site name.",
    )
    semantic_search: SiteSemanticSearchConfig = Field(
        default_factory=SiteSemanticSearchConfig,
        title="Semantic search",
        description="Site-level semantic search override; unset values inherit from the global setting.",
    )
    retention_policy: RetentionPolicyConfig | None = Field(
        default=None,
        title="Retention policy",
        description="Optional site-level retention override; unset values inherit from the global policy.",
    )
    capacity_budget: CapacityBudgetConfig | None = Field(
        default=None,
        title="Capacity budget",
        description="Optional site-level capacity budget override; unset values inherit from the global budget.",
    )
    capacity_alert_thresholds: CapacityAlertThresholdsConfig | None = Field(
        default=None,
        title="Capacity alert thresholds",
        description="Optional site-level capacity alert threshold overrides; unset values inherit from the global thresholds.",
    )


DEFAULT_EDGE_AGENT_IMAGE = "ghcr.io/daniel7703/myvision:stable"
LEGACY_EDGE_AGENT_IMAGE = "ghcr.io/blakeblackshear/frigate:stable"


class EdgeNodeDeploymentConfig(FrigateBaseModel):
    """SSH deployment target settings for control-plane managed edge nodes."""

    host: str = Field(
        title="Deployment host",
        description="SSH hostname or IP address of the edge node to deploy.",
    )
    ssh_port: int = Field(
        default=22,
        ge=1,
        le=65535,
        title="SSH port",
        description="SSH port used to reach the edge node deployment host.",
    )
    username: str = Field(
        default="root",
        title="SSH username",
        description="SSH username used to deploy the edge node.",
    )
    identity_file: str | None = Field(
        default=None,
        title="SSH identity file",
        description="Optional private key path on the control plane for SSH authentication when no password is set.",
    )
    password: str | None = Field(
        default=None,
        repr=False,
        title="SSH password",
        description="Optional SSH password used for deployment. When set, password authentication is used instead of key files.",
    )
    remote_dir: str | None = Field(
        default=None,
        title="Remote deployment directory",
        description="Optional absolute directory on the edge node for generated config and media. Defaults to /opt/frigate-edge/<node_id>.",
    )
    image: str = Field(
        default=DEFAULT_EDGE_AGENT_IMAGE,
        title="Edge agent image",
        description="Base container image used when deploying the edge agent. The control plane overlays its current runtime code and web assets onto this image on the target host before starting the edge agent.",
    )
    control_plane_url: str | None = Field(
        default=None,
        title="Control plane URL override",
        description="Optional control plane WebSocket URL advertised to the deployed edge agent. Derived from the request URL when unset, replacing loopback hosts with the control plane address used to reach the edge node.",
    )
    media_port: int = Field(
        default=5002,
        ge=1,
        le=65535,
        title="Edge media port",
        description="Host port exposed by the deployed edge agent media listener.",
    )
    public_base_url: str | None = Field(
        default=None,
        title="Edge public media URL",
        description="Optional client-facing edge media origin for direct signed media URLs. Defaults to http://<host>:<media_port>.",
    )

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        host = value.strip()
        if (
            not host
            or any(char.isspace() for char in host)
            or not all(char.isalnum() or char in ".:_-" for char in host)
            or host.startswith("-")
        ):
            raise ValueError("host must be a hostname or IP address without whitespace")
        return host

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str) -> str:
        username = value.strip()
        if (
            not username
            or not all(char.isalnum() or char in "._-" for char in username)
            or username.startswith("-")
        ):
            raise ValueError(
                "username must contain only letters, numbers, dots, dashes, or underscores"
            )
        return username

    @field_validator("identity_file")
    @classmethod
    def validate_identity_file(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned or "\n" in cleaned or "\r" in cleaned or "\x00" in cleaned:
            raise ValueError("identity_file must be a valid local path")
        return cleaned

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if "\n" in value or "\r" in value or "\x00" in value:
            raise ValueError("password must not contain line breaks or null characters")
        return value

    @field_validator("remote_dir")
    @classmethod
    def validate_remote_dir(cls, value: str | None) -> str | None:
        if value is None:
            return None
        directory = value.strip()
        if (
            not directory.startswith("/")
            or ".." in directory.split("/")
            or not all(char.isalnum() or char in "._/-" for char in directory)
        ):
            raise ValueError(
                "remote_dir must be an absolute path without unsupported characters"
            )
        return directory.rstrip("/") or "/"

    @field_validator("image")
    @classmethod
    def validate_image(cls, value: str) -> str:
        image = value.strip()
        if image == LEGACY_EDGE_AGENT_IMAGE:
            return DEFAULT_EDGE_AGENT_IMAGE
        if not image or not all(char.isalnum() or char in "._/:@-" for char in image):
            raise ValueError("image must be a valid container image reference")
        return image

    @field_validator("control_plane_url")
    @classmethod
    def validate_control_plane_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        url = value.strip()
        if not url.startswith(("ws://", "wss://", "http://", "https://")):
            raise ValueError("control_plane_url must use ws, wss, http, or https")
        if len(url.split("://", 1)[1]) == 0:
            raise ValueError("control_plane_url must include a host")
        return url

    @field_validator("public_base_url")
    @classmethod
    def validate_public_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        url = value.strip()
        if not url.startswith(("http://", "https://")):
            raise ValueError("public_base_url must use http or https")
        if len(url.split("://", 1)[1]) == 0 or "?" in url or "#" in url:
            raise ValueError(
                "public_base_url must include a host without query or fragment"
            )
        return url.rstrip("/")


class EdgeNodeConfig(FrigateBaseModel):
    site: str | None = Field(
        default=None,
        title="Site",
        description="Site that owns this edge node. A site may contain multiple edge nodes.",
    )
    capabilities: list[str] = Field(
        default_factory=list,
        title="Capabilities",
        description="Hardware and software capabilities advertised by this edge node, such as gpu or npu.",
    )
    capacity_budget: CapacityBudgetConfig | None = Field(
        default=None,
        title="Capacity budget",
        description="Optional capacity budget override for this edge node.",
    )
    deployment: EdgeNodeDeploymentConfig | None = Field(
        default=None,
        title="Edge node deployment",
        description="Optional SSH deployment target used by the control plane to deploy this edge node.",
    )
