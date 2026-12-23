"""Admin APIs for cameras that a registered brand provider resolves.

Every endpoint is admin only, every saved credential is masked, and every
failure answers with a classified reason that never carries a credential. A
provider that is not in the registry cannot be reached from here at all.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from myVision.api.auth import require_role
from myVision.api.defs.request.brand_camera_body import (
    BrandAccountSaveBody,
    BrandCameraCreateBody,
    BrandEventClipBody,
)
from myVision.api.defs.response.brand_camera_response import (
    BrandAccountResponse,
    BrandAccountSaveResponse,
    BrandAccountsResponse,
    BrandCameraCreateResponse,
    BrandCameraDeleteResponse,
    BrandCameraRefreshResponse,
    BrandCameraResponse,
    BrandCamerasResponse,
    BrandDiscoveryResponse,
    BrandEventClipResponse,
    BrandProvidersResponse,
)
from myVision.api.defs.tags import Tags
from myVision.brand_camera.clips import fetch_event_clip
from myVision.brand_camera.config import (
    SharedStreamError,
    account_credentials,
    change_brand_binding,
    create_brand_camera,
    delete_brand_camera,
    discover_devices,
    ensure_provider,
    refresh_brand_camera,
    save_brand_account,
)
from myVision.brand_camera.errors import BrandCameraError, BrandCameraFailure
from myVision.brand_camera.registry import (
    BrandCapability,
    credential_fields,
    list_providers,
    unsupported_capability_reason,
)
from myVision.brand_camera.state import BrandCameraBinding, BrandCameraStateStore
from myVision.config.brand_camera import ACCOUNT_ID_PATTERN
from myVision.const import REDACTED_CREDENTIAL_SENTINEL

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.brand_camera])

_ACCOUNT_ID_RE = re.compile(ACCOUNT_ID_PATTERN)


def _store(request: Request) -> BrandCameraStateStore:
    """Return the binding store of this app, creating the default one once."""
    store = getattr(request.app.state, "brand_camera_state_store", None)

    if store is None:
        store = BrandCameraStateStore()
        request.app.state.brand_camera_state_store = store

    return store


def _failure(error: BrandCameraError) -> JSONResponse:
    """Return the classified failure response of a brand camera error."""
    content: dict[str, Any] = {
        "success": False,
        "code": error.code,
        "message": error.message,
    }

    if isinstance(error, SharedStreamError):
        content["cameras"] = error.cameras

    return JSONResponse(content=content, status_code=error.status_code)


def _camera_payload(binding: BrandCameraBinding) -> BrandCameraResponse:
    """Return the response payload of one binding."""
    return BrandCameraResponse(
        camera=binding.camera,
        provider=binding.provider,
        account=binding.account,
        device_id=binding.device_id,
        device_name=binding.device_name,
        stream_name=binding.stream_name,
        last_error=binding.last_error,
        last_error_code=binding.last_error_code,
        last_error_at=binding.last_error_at,
    )


def _provider_payload(provider: Any) -> dict[str, Any]:
    """Return the response payload of one registered provider."""
    unsupported = {}

    for capability in BrandCapability:
        reason = unsupported_capability_reason(provider.id, capability)

        if reason is not None:
            unsupported[capability.value] = reason

    return {
        "id": provider.id,
        "display_name": provider.display_name,
        "capabilities": sorted(
            capability.value for capability in provider.capabilities
        ),
        "discovery_scope": provider.discovery_scope.value,
        "credential_fields": [
            {
                "name": field.name,
                "title": field.title,
                "kind": field.kind.value,
                "required": field.required,
                "secret": True,
                "description": field.description,
            }
            for field in provider.credential_fields
        ],
        "interface": {
            "source": provider.interface.source.value,
            "documentation": provider.interface.documentation,
            "endpoints": list(provider.interface.endpoints),
            "min_version": provider.interface.min_version,
        },
        "constraints": {
            "supported_models": list(provider.constraints.supported_models),
            "required_firmware": provider.constraints.required_firmware,
            "network_requirements": list(provider.constraints.network_requirements),
            "capability_gaps": list(provider.constraints.capability_gaps),
            "known_limitations": list(provider.constraints.known_limitations),
            "stream_source_ttl_seconds": provider.constraints.stream_source_ttl_seconds,
        },
        "unsupported_capabilities": unsupported,
    }


def _account_payload(
    account_id: str, provider: str, credentials: dict[str, str], cameras: list[str]
) -> dict[str, Any]:
    """Return the response payload of one account with masked credentials."""
    return {
        "id": account_id,
        "provider": provider,
        "credentials": credentials,
        "cameras": cameras,
    }


def _masked_credentials(provider: str, values: dict[str, str]) -> dict[str, str]:
    """Return the declared credential fields with every saved value masked."""
    return {
        field.name: REDACTED_CREDENTIAL_SENTINEL
        for field in credential_fields(provider)
        if values.get(field.name)
    }


def _saved_account(request: Request, account_id: str) -> BrandAccountResponse:
    """Return one saved account with masked credentials."""
    config = request.app.frigate_config
    account = account_credentials(config, account_id)

    return BrandAccountResponse(
        **_account_payload(
            account_id,
            account.provider,
            _masked_credentials(account.provider, dict(account.values)),
            _store(request).cameras_for_account(account_id),
        )
    )


def _declared_credentials(provider: str, credentials: dict[str, Any]) -> dict[str, Any]:
    """Return the submitted credentials the provider declares.

    Args:
        provider: Identifier of the registered provider.
        credentials: Submitted credential values.

    Returns:
        The declared fields with their submitted values.

    Raises:
        BrandCameraError: A submitted field is not declared by the provider.
    """
    declared = {field.name for field in credential_fields(provider)}
    unknown = sorted(set(credentials) - declared)

    if unknown:
        raise BrandCameraError(
            BrandCameraFailure.invalid_request,
            f"Credential field '{unknown[0]}' is not declared by provider "
            f"'{provider}'; declared fields: {', '.join(sorted(declared)) or 'none'}",
        )

    return {name: credentials[name] for name in declared if name in credentials}


@router.get(
    "/brand_cameras/providers",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=BrandProvidersResponse,
)
def get_brand_providers():
    """List every registered provider with its capabilities and constraints."""
    return {"providers": [_provider_payload(provider) for provider in list_providers()]}


@router.get(
    "/brand_cameras/accounts",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=BrandAccountsResponse,
)
def get_brand_accounts(request: Request):
    """List the configured accounts with masked credentials."""
    config = request.app.frigate_config
    accounts = getattr(getattr(config, "brand_cameras", None), "accounts", {}) or {}
    store = _store(request)

    return {
        "accounts": [
            _account_payload(
                account_id,
                account.provider,
                _masked_credentials(account.provider, account.credential_values()),
                store.cameras_for_account(account_id),
            )
            for account_id, account in accounts.items()
        ]
    }


@router.put(
    "/brand_cameras/accounts/{account_id}",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=BrandAccountSaveResponse,
)
def save_brand_account_endpoint(
    request: Request, account_id: str, body: BrandAccountSaveBody
):
    """Save one account and re-resolve the cameras bound to it."""
    if not _ACCOUNT_ID_RE.fullmatch(account_id):
        return _failure(
            BrandCameraError(
                BrandCameraFailure.invalid_request,
                "Account identifiers must start with a letter or digit and may "
                "contain letters, digits, '_', '.' and '-'",
            )
        )

    try:
        ensure_provider(body.provider)
        credentials = _declared_credentials(body.provider, body.credentials)
        save_brand_account(request, account_id, body.provider, credentials)
    except BrandCameraError as error:
        return _failure(error)

    store = _store(request)
    refreshed: list[str] = []
    failed: list[dict[str, str]] = []

    for camera in store.cameras_for_account(account_id):
        try:
            refresh_brand_camera(request, store, camera)
        except BrandCameraError as error:
            logger.warning(
                "Brand camera %s could not be refreshed after the account change: %s",
                camera,
                error.code,
            )
            failed.append(
                {"camera": camera, "code": error.code, "message": error.message}
            )
        else:
            refreshed.append(camera)

    return {
        "success": True,
        "account": _saved_account(request, account_id),
        "refreshed_cameras": refreshed,
        "failed_cameras": failed,
    }


@router.post(
    "/brand_cameras/accounts/{account_id}/discover",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=BrandDiscoveryResponse,
)
def discover_brand_account(request: Request, account_id: str):
    """Discover the cameras of one account."""
    store = _store(request)
    config = request.app.frigate_config

    try:
        credentials = account_credentials(config, account_id)
        devices = discover_devices(config, account_id)
    except BrandCameraError as error:
        return _failure(error)

    provider = next(
        provider for provider in list_providers() if provider.id == credentials.provider
    )

    return {
        "success": True,
        "provider": credentials.provider,
        "scope": provider.discovery_scope.value,
        "devices": [
            {
                "device_id": device.device_id,
                "name": device.name,
                "online": device.online,
                "available": device.available,
                "bound_camera": store.camera_for_device(account_id, device.device_id),
                "constraint_message": device.constraint_message,
            }
            for device in devices
        ],
    }


@router.get(
    "/brand_cameras/cameras",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=BrandCamerasResponse,
)
def get_brand_cameras(request: Request):
    """List every camera bound to a provider account."""
    return {
        "cameras": [
            _camera_payload(binding) for binding in _store(request).all().values()
        ]
    }


@router.post(
    "/brand_cameras/cameras",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=BrandCameraCreateResponse,
)
def create_brand_camera_endpoint(request: Request, body: BrandCameraCreateBody):
    """Create one brand camera from a discovered device."""
    name = body.name.strip()

    try:
        binding = create_brand_camera(
            request, _store(request), name, body.account, body.device_id
        )
    except BrandCameraError as error:
        return _failure(error)

    return {
        "success": True,
        "camera": _camera_payload(binding),
        "restart_required": True,
        "go2rtc_restarted": True,
    }


@router.delete(
    "/brand_cameras/cameras/{camera}",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=BrandCameraDeleteResponse,
)
def delete_brand_camera_endpoint(request: Request, camera: str):
    """Remove one brand camera, its go2rtc stream and its binding."""
    try:
        delete_brand_camera(request, _store(request), camera)
    except BrandCameraError as error:
        return _failure(error)

    return {"success": True, "camera": camera, "go2rtc_restarted": True}


@router.post(
    "/brand_cameras/cameras/{camera}/refresh",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=BrandCameraRefreshResponse,
)
def refresh_brand_camera_endpoint(request: Request, camera: str):
    """Re-resolve the stream source of one brand camera."""
    try:
        binding = refresh_brand_camera(request, _store(request), camera)
    except BrandCameraError as error:
        return _failure(error)

    return {
        "success": True,
        "camera": _camera_payload(binding),
        "go2rtc_restarted": True,
    }


@router.post(
    "/brand_cameras/cameras/{camera}/clips",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=BrandEventClipResponse,
)
def fetch_brand_camera_clip(request: Request, camera: str, body: BrandEventClipBody):
    """Pull one event clip of a brand camera and register it as an export."""
    try:
        export = fetch_event_clip(
            request, _store(request), camera, body.clip_id, body.name
        )
    except BrandCameraError as error:
        return _failure(error)

    return {"success": True, "export": export}


@router.put(
    "/brand_cameras/cameras/{camera}/binding",
    dependencies=[Depends(require_role(["admin"]))],
    response_model=BrandCameraRefreshResponse,
)
def change_brand_camera_binding(
    request: Request, camera: str, body: BrandCameraCreateBody
):
    """Point one brand camera at another account or device."""
    try:
        binding = change_brand_binding(
            request, _store(request), camera, body.account, body.device_id
        )
    except BrandCameraError as error:
        return _failure(error)

    return {
        "success": True,
        "camera": _camera_payload(binding),
        "go2rtc_restarted": True,
    }


__all__ = ["router"]
