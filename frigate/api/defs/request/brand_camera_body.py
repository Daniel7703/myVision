"""Request models for the brand camera admin APIs."""

from typing import Any

from pydantic import BaseModel, Field


class BrandAccountSaveBody(BaseModel):
    """Save one brand account.

    Attributes:
        provider: Identifier of the registered provider.
        credentials: Declared credential field values. A field that still holds
            the redaction sentinel keeps its saved value, and an empty value
            clears the field.
    """

    provider: str = Field(
        description="Registered brand provider this account belongs to"
    )
    credentials: dict[str, Any] = Field(
        default_factory=dict,
        description="Credential field values the provider declares",
    )


class BrandCameraCreateBody(BaseModel):
    """Create one brand camera from a discovered device."""

    name: str = Field(description="Name of the new camera and its go2rtc stream")
    account: str = Field(description="Identifier of the configured brand account")
    device_id: str = Field(
        description="Stable identifier of the device inside the account"
    )


class BrandEventClipBody(BaseModel):
    """Pull one event clip of a brand camera."""

    clip_id: str = Field(description="Identifier of the clip inside the account")
    name: str | None = Field(
        default=None,
        description="Display name of the export. The provider name is used when it is not given.",
    )


__all__ = [
    "BrandAccountSaveBody",
    "BrandCameraCreateBody",
    "BrandEventClipBody",
]
