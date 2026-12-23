"""Adapter lookup for the registered brand camera providers.

The mapping from a provider identifier to its adapter module is static, like
the registry itself, so an unregistered provider can never be reached. Adapters
are imported on demand so that importing the registry stays cheap.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable

from myVision.brand_camera.errors import BrandCameraError, BrandCameraFailure
from myVision.brand_camera.providers.base import BrandCameraAdapter
from myVision.brand_camera.registry import known_provider_ids

_ADAPTER_MODULES: dict[str, str] = {
    "reolink": "myVision.brand_camera.providers.reolink",
}


def get_adapter(provider_id: str) -> BrandCameraAdapter:
    """Return a new adapter instance for a registered provider.

    Args:
        provider_id: Identifier of a registered provider.

    Returns:
        A fresh adapter instance.

    Raises:
        BrandCameraError: The provider is not registered.
    """
    module_name = _ADAPTER_MODULES.get(provider_id)

    if module_name is None:
        supported = ", ".join(known_provider_ids()) or "none"
        raise BrandCameraError(
            BrandCameraFailure.unknown_provider,
            f"Brand '{provider_id}' is not supported; supported brands: {supported}",
            provider=provider_id,
        )

    module = importlib.import_module(module_name)
    create_adapter: Callable[[], BrandCameraAdapter] = getattr(module, "create_adapter")

    return create_adapter()


__all__ = ["get_adapter"]
