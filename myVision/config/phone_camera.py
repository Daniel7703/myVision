"""Phone camera configuration."""

from urllib.parse import urlsplit

from pydantic import Field, field_validator

from .base import FrigateBaseModel


__all__ = ["PhoneCameraConfig"]


class PhoneCameraConfig(FrigateBaseModel):
    public_url: str | None = Field(
        default=None,
        title="Public URL",
        description="Absolute URL phones use to reach myVision, for example https://nvr.example.com:8971/. It may include a path prefix.",
    )

    @field_validator("public_url", mode="before")
    @classmethod
    def validate_public_url(cls, value: object) -> str | None:
        """Reject values that cannot be used as a pairing base URL."""
        if value is None:
            return None

        text = str(value).strip()
        if not text:
            return None

        parsed = urlsplit(text)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(
                "phone_camera.public_url must be an absolute http or https URL"
            )

        if parsed.query or parsed.fragment:
            raise ValueError(
                "phone_camera.public_url must not include a query string or fragment"
            )

        return text
