from pydantic import BaseModel, Field
from pydantic.json_schema import SkipJsonSchema

from myVision.review.types import SeverityEnum


class ReviewQueryParams(BaseModel):
    cameras: str = "all"
    labels: str = "all"
    zones: str = "all"
    reviewed: int | SkipJsonSchema[None] = None
    limit: int | SkipJsonSchema[None] = Field(default=100, ge=1, le=5000)
    severity: SeverityEnum | SkipJsonSchema[None] = None
    before: float | SkipJsonSchema[None] = None
    after: float | SkipJsonSchema[None] = None
    sort: str | SkipJsonSchema[None] = None
    cursor: str | SkipJsonSchema[None] = None
    fields: str | SkipJsonSchema[None] = None


class ReviewSummaryQueryParams(BaseModel):
    cameras: str = "all"
    labels: str = "all"
    zones: str = "all"
    timezone: str = "UTC"


class ReviewActivityMotionQueryParams(BaseModel):
    cameras: str = "all"
    before: float | SkipJsonSchema[None] = None
    after: float | SkipJsonSchema[None] = None
    scale: int = 30
