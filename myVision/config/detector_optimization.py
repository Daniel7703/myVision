"""Configuration for automatic detector hardware optimization."""

from pydantic import Field

from .base import FrigateBaseModel


class DetectorOptimizationConfig(FrigateBaseModel):
    """How detectors adapt a model to the hardware they run on."""

    auto_optimize: bool = Field(
        default=True,
        title="Automatic optimization",
        description="Export and load optimized artifacts for the hardware a detector runs on. When disabled, detectors load the original model format and never export or load an optimized artifact. A change takes effect when a detector process restarts.",
    )
