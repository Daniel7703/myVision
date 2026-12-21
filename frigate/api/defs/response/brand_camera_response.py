"""Response models for the brand camera admin APIs."""

from pydantic import BaseModel, Field


class BrandCredentialFieldResponse(BaseModel):
    """One credential field a provider declares."""

    name: str = Field(description="Field name inside an account")
    title: str = Field(description="Human readable field title")
    kind: str = Field(
        description="Value kind, such as username, password, token or host"
    )
    required: bool = Field(description="Whether the provider requires the field")
    secret: bool = Field(description="Every declared field is treated as a credential")
    description: str = Field(description="What the field holds")


class BrandInterfaceResponse(BaseModel):
    """The documented interface an adapter is allowed to call."""

    source: str = Field(description="Kind of interface the adapter uses")
    documentation: str = Field(description="What the interface is")
    endpoints: list[str] = Field(description="Endpoints and paths the adapter calls")
    min_version: str | None = Field(
        default=None, description="Minimum firmware or API version, when one is known"
    )


class BrandConstraintsResponse(BaseModel):
    """What an administrator has to know before connecting a camera."""

    supported_models: list[str] = Field(description="Supported device range")
    required_firmware: str = Field(description="Required firmware condition")
    network_requirements: list[str] = Field(description="Network conditions")
    capability_gaps: list[str] = Field(
        description="Capabilities the provider does not offer"
    )
    known_limitations: list[str] = Field(description="Known limitations")
    stream_source_ttl_seconds: int | None = Field(
        default=None,
        description="Lifetime of a resolved stream source, when it is short lived",
    )


class BrandProviderResponse(BaseModel):
    """One registered provider and everything declared about it."""

    id: str = Field(description="Provider identifier")
    display_name: str = Field(description="Human readable provider name")
    capabilities: list[str] = Field(description="Capabilities the provider declares")
    discovery_scope: str = Field(description="Where discovery looks for cameras")
    credential_fields: list[BrandCredentialFieldResponse] = Field(
        description="Credential fields an account of this provider declares"
    )
    interface: BrandInterfaceResponse = Field(description="Documented interface used")
    constraints: BrandConstraintsResponse = Field(description="Declared constraints")
    unsupported_capabilities: dict[str, str] = Field(
        default_factory=dict,
        description="Capability identifier mapped to the readable reason it is not offered",
    )


class BrandProvidersResponse(BaseModel):
    """Every registered provider."""

    providers: list[BrandProviderResponse]


class BrandAccountResponse(BaseModel):
    """One configured account with masked credentials."""

    id: str = Field(description="Account identifier")
    provider: str = Field(description="Registered provider this account belongs to")
    credentials: dict[str, str] = Field(
        description="Declared credential fields. A saved value is the redaction sentinel."
    )
    cameras: list[str] = Field(description="Cameras bound to this account")


class BrandAccountsResponse(BaseModel):
    """Every configured account."""

    accounts: list[BrandAccountResponse]


class BrandFailedCameraResponse(BaseModel):
    """One camera that could not be refreshed after an account change."""

    camera: str = Field(description="Camera name")
    code: str = Field(description="Failure category")
    message: str = Field(description="Readable reason without credentials")


class BrandAccountSaveResponse(BaseModel):
    """Result of saving one account."""

    success: bool = Field(description="Whether the account was saved")
    account: BrandAccountResponse = Field(description="The saved account")
    refreshed_cameras: list[str] = Field(
        default_factory=list, description="Cameras whose stream was re-resolved"
    )
    failed_cameras: list[BrandFailedCameraResponse] = Field(
        default_factory=list,
        description="Cameras whose stream could not be re-resolved",
    )


class BrandDeviceResponse(BaseModel):
    """One device a provider found for an account."""

    device_id: str = Field(description="Stable identifier inside the account")
    name: str = Field(description="Display name the provider reports")
    online: bool = Field(description="Whether the device reports itself online")
    available: bool = Field(description="Whether the device can be connected now")
    bound_camera: str | None = Field(
        default=None, description="Camera already bound to this device"
    )
    constraint_message: str | None = Field(
        default=None, description="Readable reason when a constraint is not met"
    )


class BrandDiscoveryResponse(BaseModel):
    """Result of one discovery run."""

    success: bool = Field(description="Whether discovery succeeded")
    provider: str = Field(description="Provider the account belongs to")
    scope: str = Field(description="Scope discovery used")
    devices: list[BrandDeviceResponse] = Field(description="Discovered devices")


class BrandCameraResponse(BaseModel):
    """One camera bound to a provider account and device."""

    camera: str = Field(description="Camera name")
    provider: str = Field(description="Registered provider identifier")
    account: str = Field(description="Account identifier")
    device_id: str = Field(description="Stable device identifier inside the account")
    device_name: str = Field(description="Display name the provider reports")
    stream_name: str = Field(description="go2rtc stream this camera consumes")
    last_error: str | None = Field(default=None, description="Readable last failure")
    last_error_code: str | None = Field(
        default=None, description="Last failure category"
    )
    last_error_at: float | None = Field(
        default=None, description="Unix time of the last failure"
    )


class BrandCamerasResponse(BaseModel):
    """Every camera bound to a provider account."""

    cameras: list[BrandCameraResponse]


class BrandCameraCreateResponse(BaseModel):
    """Result of creating one brand camera."""

    success: bool = Field(description="Whether the camera was created")
    camera: BrandCameraResponse = Field(description="The created camera")
    restart_required: bool = Field(
        description="Whether myVision must restart to start it"
    )
    go2rtc_restarted: bool = Field(description="Whether go2rtc was restarted")


class BrandCameraDeleteResponse(BaseModel):
    """Result of deleting one brand camera."""

    success: bool = Field(description="Whether the camera was deleted")
    camera: str = Field(description="Name of the deleted camera")
    go2rtc_restarted: bool = Field(description="Whether go2rtc was restarted")


class BrandCameraRefreshResponse(BaseModel):
    """Result of refreshing one brand camera."""

    success: bool = Field(description="Whether the camera was refreshed")
    camera: BrandCameraResponse = Field(description="The refreshed camera")
    go2rtc_restarted: bool = Field(description="Whether go2rtc was restarted")


class BrandExportResponse(BaseModel):
    """One registered event clip export."""

    id: str = Field(description="Export identifier")
    camera: str = Field(description="Camera the clip belongs to")
    name: str = Field(description="Export name")
    video_path: str = Field(description="Path of the exported video")
    thumb_path: str = Field(
        description="Path of the export thumbnail, empty when none exists"
    )
    date: float = Field(description="Unix time the clip starts at")


class BrandEventClipResponse(BaseModel):
    """Result of pulling one event clip."""

    success: bool = Field(description="Whether the clip was stored")
    export: BrandExportResponse = Field(description="The registered export")


class BrandFailureResponse(BaseModel):
    """A classified failure."""

    success: bool = Field(default=False, description="Always false")
    code: str = Field(description="Stable failure category")
    message: str = Field(description="Readable reason without credentials")
    cameras: list[str] | None = Field(
        default=None,
        description="Cameras that share a stream, for a shared stream refusal",
    )


__all__ = [
    "BrandAccountResponse",
    "BrandAccountSaveResponse",
    "BrandAccountsResponse",
    "BrandCameraCreateResponse",
    "BrandCameraDeleteResponse",
    "BrandCameraRefreshResponse",
    "BrandCameraResponse",
    "BrandCamerasResponse",
    "BrandConstraintsResponse",
    "BrandCredentialFieldResponse",
    "BrandDeviceResponse",
    "BrandDiscoveryResponse",
    "BrandEventClipResponse",
    "BrandExportResponse",
    "BrandFailedCameraResponse",
    "BrandFailureResponse",
    "BrandInterfaceResponse",
    "BrandProviderResponse",
    "BrandProvidersResponse",
]
