"""Response models for local camera discovery, state, and publishing."""

from typing import Literal

from pydantic import BaseModel, Field

LocalCameraKind = Literal["device", "browser"]


class LocalCameraDeviceResponse(BaseModel):
    """A single V4L2 device visible to myVision."""

    path: str = Field(description="Device path such as /dev/video0")
    name: str = Field(description="Device name reported by the kernel or sysfs")
    available: bool = Field(description="Whether the device can capture video")
    readable: bool = Field(description="Whether myVision can open the device")
    capture: bool = Field(description="Whether the device exposes video capture")
    error: str | None = Field(
        default=None,
        description="Human-readable reason the device is unavailable",
    )
    width: int | None = Field(default=None, description="Detected frame width")
    height: int | None = Field(default=None, description="Detected frame height")
    fps: float | None = Field(default=None, description="Detected frame rate")
    pixel_format: str | None = Field(
        default=None,
        description="Pixel format used for the camera stream",
    )
    codec: str | None = Field(default=None, description="Detected video codec")
    formats: list[str] = Field(
        default_factory=list,
        description="Pixel formats advertised by the device",
    )


class LocalCameraDevicesResponse(BaseModel):
    """Devices exposed to myVision and whether sysfs discovery is available."""

    devices: list[LocalCameraDeviceResponse]
    sysfs_available: bool


class LocalCameraProbeResponse(BaseModel):
    """Result of probing one selected device."""

    success: bool
    device: LocalCameraDeviceResponse


class LocalCameraStatus(BaseModel):
    """Current configuration and publishing state of one local camera."""

    camera: str
    kind: LocalCameraKind
    device: str | None = None
    version: int
    configured: bool
    stream_configured: bool
    online: bool
    device_available: bool | None = None
    last_publish_at: float | None = None
    never_published: bool
    error: str | None = None


class LocalCamerasResponse(BaseModel):
    """All local cameras managed by this feature."""

    cameras: list[LocalCameraStatus]


class LocalCameraMutationResponse(BaseModel):
    """Result of creating, changing, or deleting a local camera."""

    success: bool
    camera: LocalCameraStatus


class LocalCameraCreateResponse(BaseModel):
    """Result of creating a local camera.

    Browser cameras also include a short-lived publish token; device cameras
    leave the token fields unset.
    """

    success: bool
    camera: LocalCameraStatus
    device_token: str | None = None
    token_type: str | None = None
    expires_at: int | None = None
    publish_path: str | None = None


class LocalCameraTokenResponse(BaseModel):
    """A short-lived token used to publish one browser camera."""

    success: bool
    camera: LocalCameraStatus
    device_token: str
    token_type: str
    expires_at: int
    publish_path: str


class LocalCameraDeleteResponse(BaseModel):
    """Result of deleting a local camera."""

    success: bool


__all__ = [
    "LocalCameraCreateResponse",
    "LocalCameraDeleteResponse",
    "LocalCameraDeviceResponse",
    "LocalCameraDevicesResponse",
    "LocalCameraKind",
    "LocalCameraMutationResponse",
    "LocalCameraProbeResponse",
    "LocalCameraStatus",
    "LocalCameraTokenResponse",
    "LocalCamerasResponse",
]
