"""Transform kinds available to the frame privacy stage.

A kind declares the parameters it accepts, the allowed range of each
parameter, whether it can be expressed as an ffmpeg filter and whether it
needs a runtime this deployment does not ship. Config validation reads the
same declarations, so a new kind only has to be registered here and it
inherits the scope, validation, frame rate cap and degradation contract.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import cv2
import numpy as np

logger = logging.getLogger(__name__)

# Applies one transform to a BGR frame and returns the transformed frame.
TransformFn = Callable[[np.ndarray, Mapping[str, float]], np.ndarray]

# Builds the ffmpeg filter that applies the same transform to a whole frame.
FilterFn = Callable[[Mapping[str, float]], str]


@dataclass(frozen=True)
class TransformParamSpec:
    """One parameter a transform kind accepts.

    Attributes:
        name: The parameter name used in the config
        minimum: Lowest allowed value
        maximum: Highest allowed value
        default: Value used when the config omits the parameter
        integer: Whether the value has to be a whole number
        description: Readable description used in error messages
    """

    name: str
    minimum: float
    maximum: float
    default: float
    integer: bool
    description: str

    def describe_range(self) -> str:
        """Return the allowed range in a form that fits an error message."""
        if self.integer:
            return f"{int(self.minimum)} to {int(self.maximum)}"

        return f"{self.minimum} to {self.maximum}"

    def coerce(self, value: object) -> float:
        """Return the value as a float, keeping whole numbers for int params.

        Args:
            value: The value taken from the config

        Returns:
            The value as a float

        Raises:
            TypeError: If the value is not a number
            ValueError: If an integer parameter is not a whole number
        """
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError("value must be a number")

        numeric = float(value)

        if self.integer and numeric != int(numeric):
            raise ValueError("value must be a whole number")

        return float(int(numeric)) if self.integer else numeric


@dataclass(frozen=True)
class TransformKindSpec:
    """One registered transform kind.

    Attributes:
        name: The kind name used in the config
        description: Readable description of what the kind does
        params: The parameters the kind accepts
        apply: Applies the transform in process, or None when the kind has no
            implementation in this deployment
        ffmpeg_filter: Builds the whole-frame ffmpeg filter, or None when the
            kind cannot be expressed as one
        requires_extra_runtime: Whether the kind needs a runtime that is not
            part of the first batch
        unavailable_reason: Readable reason shown while the kind has no
            implementation
    """

    name: str
    description: str
    params: tuple[TransformParamSpec, ...]
    apply: TransformFn | None = None
    ffmpeg_filter: FilterFn | None = None
    requires_extra_runtime: bool = False
    unavailable_reason: str | None = None

    @property
    def available(self) -> bool:
        """Whether this deployment can apply the kind."""
        return self.apply is not None

    def param(self, name: str) -> TransformParamSpec | None:
        """Return the declaration of one parameter, or None when undeclared."""
        for spec in self.params:
            if spec.name == name:
                return spec

        return None

    def param_names(self) -> tuple[str, ...]:
        """Return every declared parameter name."""
        return tuple(spec.name for spec in self.params)

    def defaults(self) -> dict[str, float]:
        """Return the default value of every declared parameter."""
        return {spec.name: spec.default for spec in self.params}


_KINDS: dict[str, TransformKindSpec] = {}


def register_kind(spec: TransformKindSpec) -> None:
    """Register a transform kind under its own name.

    Args:
        spec: The kind to register
    """
    _KINDS[spec.name] = spec


def get_kind(name: str | None) -> TransformKindSpec | None:
    """Return the registered kind with this name, or None when unknown."""
    if name is None:
        return None

    return _KINDS.get(name)


def known_kind_names() -> tuple[str, ...]:
    """Return every registered kind name, in registration order."""
    return tuple(_KINDS.keys())


def kind_choices() -> list[dict[str, object]]:
    """Return every registered kind with the parameters it declares."""
    return [
        {
            "name": spec.name,
            "description": spec.description,
            "available": spec.available,
            "requires_extra_runtime": spec.requires_extra_runtime,
            "params": [
                {
                    "name": param.name,
                    "minimum": param.minimum,
                    "maximum": param.maximum,
                    "default": param.default,
                    "integer": param.integer,
                    "description": param.description,
                }
                for param in spec.params
            ],
        }
        for spec in _KINDS.values()
    ]


def _apply_blur(frame: np.ndarray, params: Mapping[str, float]) -> np.ndarray:
    sigma = float(params["strength"])
    return cv2.GaussianBlur(frame, (0, 0), sigmaX=sigma, sigmaY=sigma)


def _blur_filter(params: Mapping[str, float]) -> str:
    return f"gblur=sigma={float(params['strength'])}"


def _apply_pixelize(frame: np.ndarray, params: Mapping[str, float]) -> np.ndarray:
    block = max(1, int(params["block_size"]))
    height, width = frame.shape[:2]
    small = cv2.resize(
        frame,
        (max(1, width // block), max(1, height // block)),
        interpolation=cv2.INTER_AREA,
    )
    return cv2.resize(small, (width, height), interpolation=cv2.INTER_NEAREST)


def _pixelize_filter(params: Mapping[str, float]) -> str:
    block = max(1, int(params["block_size"]))
    return f"scale=iw/{block}:ih/{block}:flags=area,scale=iw:ih:flags=neighbor"


def _apply_silhouette(frame: np.ndarray, params: Mapping[str, float]) -> np.ndarray:
    opacity = float(params["opacity"])
    filled = np.zeros_like(frame)

    if opacity >= 1.0:
        return filled

    return cv2.addWeighted(filled, opacity, frame, 1.0 - opacity, 0)


def _silhouette_filter(params: Mapping[str, float]) -> str:
    opacity = float(params["opacity"])
    return f"drawbox=x=0:y=0:w=iw:h=ih:color=black@{opacity}:t=fill"


def register_first_batch_kinds() -> None:
    """Register the kinds that ship with the first batch.

    Depth map keeps a registration slot without an implementation, so a
    config that selects it is accepted and then reported as not applied
    instead of being replaced by another kind.
    """
    register_kind(
        TransformKindSpec(
            name="blur",
            description="Gaussian blur over the selected pixels",
            params=(
                TransformParamSpec(
                    name="strength",
                    minimum=1,
                    maximum=100,
                    default=15,
                    integer=False,
                    description="Blur sigma in pixels",
                ),
            ),
            apply=_apply_blur,
            ffmpeg_filter=_blur_filter,
        )
    )
    register_kind(
        TransformKindSpec(
            name="pixelize",
            description="Block pixelation over the selected pixels",
            params=(
                TransformParamSpec(
                    name="block_size",
                    minimum=2,
                    maximum=64,
                    default=16,
                    integer=True,
                    description="Edge length of one pixel block in pixels",
                ),
            ),
            apply=_apply_pixelize,
            ffmpeg_filter=_pixelize_filter,
        )
    )
    register_kind(
        TransformKindSpec(
            name="silhouette",
            description="Solid fill over the selected pixels",
            params=(
                TransformParamSpec(
                    name="opacity",
                    minimum=0.1,
                    maximum=1.0,
                    default=1.0,
                    integer=False,
                    description="Opacity of the solid fill, 1 is fully solid",
                ),
            ),
            apply=_apply_silhouette,
            ffmpeg_filter=_silhouette_filter,
        )
    )
    register_kind(
        TransformKindSpec(
            name="depth_map",
            description="Depth map based anonymization",
            params=(
                TransformParamSpec(
                    name="threshold",
                    minimum=0,
                    maximum=1,
                    default=0.5,
                    integer=False,
                    description="Depth threshold used to select pixels",
                ),
            ),
            apply=None,
            ffmpeg_filter=None,
            requires_extra_runtime=True,
            unavailable_reason=(
                "the depth map transform needs a depth model runtime that this "
                "deployment does not provide"
            ),
        )
    )
