"""Flow counting APIs."""

import datetime
import logging
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.params import Query
from fastapi.responses import JSONResponse

from myVision.api.auth import allow_any_authenticated, get_allowed_cameras_for_filter
from myVision.api.defs.tags import Tags
from myVision.models import FlowCount

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.flow])


def _naive_utc(timestamp: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(timestamp, tz=datetime.UTC).replace(
        tzinfo=None
    )


def _resolve_timezone(name: str | None) -> datetime.tzinfo:
    if not name:
        return datetime.UTC

    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid timezone") from None


@router.get(
    "/flow/lines",
    dependencies=[Depends(allow_any_authenticated())],
)
def get_flow_lines(
    request: Request,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    """Return the counting line definitions for cameras the user may access."""
    config = request.app.frigate_config
    lines = []

    for camera in allowed_cameras:
        camera_config = config.cameras.get(camera)

        if camera_config is None:
            continue

        for line in camera_config.flow_counting.lines:
            lines.append(
                {
                    "camera": camera,
                    "name": line.name,
                    "enabled": line.enabled,
                    "coordinates": line.coordinates,
                    "labels": line.labels,
                    "forward": line.forward,
                    "reverse": line.reverse,
                    "anchor": line.anchor.value,
                }
            )

    return JSONResponse(content={"lines": lines})


@router.get(
    "/flow/summary",
    dependencies=[Depends(allow_any_authenticated())],
)
def get_flow_summary(
    request: Request,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
    camera: str | None = Query(default=None),
    line: str | None = Query(default=None),
    direction: str | None = Query(default=None),
    label: str | None = Query(default=None),
    start: float | None = Query(default=None),
    end: float | None = Query(default=None),
    bucket: Literal["hour", "day"] = Query(default="hour"),
    timezone: str | None = Query(default=None),
):
    """Return aggregate totals and a time series of crossing counts."""
    tz = _resolve_timezone(timezone)
    now = datetime.datetime.now(datetime.UTC).timestamp()
    end_ts = end if end is not None else now
    start_ts = start if start is not None else end_ts - 86400

    if start_ts >= end_ts:
        raise HTTPException(status_code=400, detail="start must be before end")

    if camera is not None and camera not in allowed_cameras:
        raise HTTPException(status_code=403, detail="Camera access denied")

    cameras = [camera] if camera is not None else allowed_cameras
    cameras = [c for c in cameras if c in allowed_cameras]

    if not cameras:
        return JSONResponse(
            content={"totals": [], "series": [], "start": start_ts, "end": end_ts}
        )

    query = FlowCount.select().where(
        (FlowCount.camera << cameras)
        & (FlowCount.bucket_start >= _naive_utc(start_ts))
        & (FlowCount.bucket_start < _naive_utc(end_ts))
    )

    if line is not None:
        query = query.where(FlowCount.line == line)

    if direction is not None:
        query = query.where(FlowCount.direction == direction)

    if label is not None:
        query = query.where(FlowCount.label == label)

    totals: dict[tuple[str, str, str, str], int] = {}
    series: dict[tuple[str, str, str, str, datetime.datetime], int] = {}

    for row in query:
        local_moment = row.bucket_start.replace(tzinfo=datetime.UTC).astimezone(tz)

        if bucket == "day":
            bucket_moment = datetime.datetime.combine(
                local_moment.date(),
                datetime.time.min,
                tzinfo=tz,
            )
        else:
            bucket_moment = local_moment.replace(minute=0, second=0, microsecond=0)

        key = (row.camera, row.line, row.direction, row.label)
        totals[key] = totals.get(key, 0) + row.count
        series_key = (*key, bucket_moment)
        series[series_key] = series.get(series_key, 0) + row.count

    total_rows = [
        {
            "camera": key[0],
            "line": key[1],
            "direction": key[2],
            "label": key[3],
            "count": count,
        }
        for key, count in sorted(totals.items())
    ]

    series_rows = [
        {
            "camera": key[0],
            "line": key[1],
            "direction": key[2],
            "label": key[3],
            "bucket_start": key[4].isoformat(),
            "count": count,
        }
        for key, count in sorted(series.items())
    ]

    return JSONResponse(
        content={
            "totals": total_rows,
            "series": series_rows,
            "start": start_ts,
            "end": end_ts,
            "bucket": bucket,
        }
    )
