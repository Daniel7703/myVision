"""Shared detector hardware adaptation.

The package probes which backends this system can actually load, exports and
caches optimized artifacts for the selected backend, verifies an artifact
against the original model, and falls back to the original model format and
finally to the CPU backend. Every step records why it was taken so the model
manager can show it.
"""

from myVision.detectors.adaptation.capabilities import (
    CAPABILITIES,
    CAPABILITIES_BY_KEY,
    BackendCapability,
    EquivalenceTolerance,
    ProbeMethod,
    ProbeStage,
    ProbeStageKind,
    SkipReason,
    ToolchainRequirement,
    capabilities_for_detector,
    capability_for,
    cpu_capability,
    ordered_capabilities,
    source_format_for_path,
)

__all__ = [
    "BackendCapability",
    "CAPABILITIES",
    "CAPABILITIES_BY_KEY",
    "EquivalenceTolerance",
    "ProbeMethod",
    "ProbeStage",
    "ProbeStageKind",
    "SkipReason",
    "ToolchainRequirement",
    "capabilities_for_detector",
    "capability_for",
    "cpu_capability",
    "ordered_capabilities",
    "source_format_for_path",
]
