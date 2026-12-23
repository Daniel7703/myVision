from typing import Literal

from pydantic import BaseModel, Field


class TrackedTargetCreateBody(BaseModel):
    """Request body for creating a tracked target."""

    name: str = Field(
        min_length=1, max_length=100, description="Friendly name of the target"
    )
    kind: Literal["face", "plate"] = Field(description="Kind of identity to match")
    enabled: bool = Field(default=True, description="Whether the target is active")
    cameras: list[str] = Field(
        default_factory=list,
        description="Camera names the target applies to, empty means all cameras",
    )
    face_name: str | None = Field(
        default=None,
        max_length=100,
        description="Face library name for face targets",
    )
    plate_pattern: str | None = Field(
        default=None, max_length=32, description="Plate text for plate targets"
    )
    match_mode: Literal["exact", "fuzzy"] = Field(
        default="exact", description="How plate text is compared"
    )
    match_distance: int | None = Field(
        default=None,
        ge=0,
        le=10,
        description="Edit distance for fuzzy plate matching",
    )
    cooldown: int = Field(
        default=60, ge=0, description="Seconds between notifications per camera"
    )
    notify: bool = Field(default=True, description="Whether a hit sends a push")
    notes: str | None = Field(default=None, description="Free form notes")


class TrackedTargetUpdateBody(BaseModel):
    """Request body for updating a tracked target.

    The target kind and the identity it references cannot be changed, because
    that would silently repoint existing hits at a different identity.
    """

    name: str | None = Field(default=None, min_length=1, max_length=100)
    enabled: bool | None = Field(default=None)
    cameras: list[str] | None = Field(default=None)
    plate_pattern: str | None = Field(default=None, max_length=32)
    match_mode: Literal["exact", "fuzzy"] | None = Field(default=None)
    match_distance: int | None = Field(default=None, ge=0, le=10)
    cooldown: int | None = Field(default=None, ge=0)
    notify: bool | None = Field(default=None)
    notes: str | None = Field(default=None)
