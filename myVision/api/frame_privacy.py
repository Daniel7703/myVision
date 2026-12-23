"""Admin only status of the frame privacy transform."""

import logging
from typing import Any

import ruamel.yaml
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from myVision.api.auth import require_role
from myVision.api.defs.tags import Tags
from myVision.config.frame_privacy import FramePrivacySettings
from myVision.frame_privacy.status import build_status_payload, resolve_saved_settings
from myVision.util.config import find_config_file

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.app])


def saved_settings() -> dict[str, FramePrivacySettings] | None:
    """Return the frame privacy settings the saved configuration holds.

    The running configuration only changes on a restart, so the saved file is
    read as well and the status can report settings that are saved but not
    applied yet.

    Returns:
        The resolved settings of every camera of the saved configuration, or
        None when the saved configuration cannot be read or holds no readable
        frame privacy section
    """
    try:
        with open(find_config_file()) as f:
            raw_config = ruamel.yaml.YAML(typ="safe").load(f.read())
    except OSError:
        logger.debug("The saved configuration could not be read")
        return None
    except ruamel.yaml.YAMLError:
        logger.debug("The saved configuration could not be parsed")
        return None

    return resolve_saved_settings(raw_config)


@router.get("/frame_privacy", dependencies=[Depends(require_role(["admin"]))])
def get_frame_privacy_status(request: Request) -> JSONResponse:
    """Return what every camera's privacy transform currently applies.

    The response holds the resolved settings of every camera, with the source
    of every value, and the state every output surface and extension path
    actually reports. A camera whose saved settings are not applied yet also
    reports them and that a restart is required. It never holds a credential or
    an absolute host path.
    """
    stats_emitter = getattr(request.app, "stats_emitter", None)
    stats_tracking = getattr(stats_emitter, "stats_tracking", None) or {}
    camera_metrics: Any = stats_tracking.get("camera_metrics")

    return JSONResponse(
        content=build_status_payload(
            request.app.frigate_config, camera_metrics, saved_settings()
        )
    )
