"""What Frigate knows about the runtime capabilities a skill may declare.

A manifest only names capabilities. Everything Frigate says about a capability,
the platform and dependency requirements it implies and the interface items it
unlocks, lives in this catalog so a skill cannot describe itself. A capability
the catalog does not know produces no hints at all.
"""

import logging
from collections.abc import Iterable
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Grants a process skill the input files the runtime stages for one request.
FILE_INPUTS = "file_inputs"


@dataclass(frozen=True)
class CapabilityInfo:
    """What Frigate knows about one runtime capability.

    Attributes:
        name: The capability name a manifest declares.
        platform_hints: Keys of the platform requirements the capability implies.
        dependency_hints: Keys of the dependencies the capability implies.
        ui_items: Identifiers of the interface items the capability unlocks.
    """

    name: str
    platform_hints: tuple[str, ...] = ()
    dependency_hints: tuple[str, ...] = ()
    ui_items: tuple[str, ...] = ()


@dataclass(frozen=True)
class CapabilityHints:
    """The hints the capabilities one skill declares add up to.

    Attributes:
        platform: Platform requirement hint keys, without duplicates.
        dependencies: Dependency requirement hint keys, without duplicates.
        ui_items: Identifiers of the interface items the skill unlocks, without
            duplicates.
        unknown: The declared capabilities the catalog does not know.
    """

    platform: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    ui_items: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()


# The runtime stages the granted inputs itself and reads no interface item, so
# `file_inputs` implies no platform, no dependency and no interface item. The
# entry stays in the catalog all the same, so a capability Frigate knows is
# told apart from one it does not know.
CAPABILITY_CATALOG: dict[str, CapabilityInfo] = {
    FILE_INPUTS: CapabilityInfo(name=FILE_INPUTS),
}


def _extend(target: list[str], values: tuple[str, ...]) -> None:
    """Append the values that are not in the target yet, keeping the order."""
    for value in values:
        if value not in target:
            target.append(value)


def capability_hints(capabilities: Iterable[str]) -> CapabilityHints:
    """Return the hints the declared capabilities add up to.

    Args:
        capabilities: The capability names a skill declares, in declaration
            order.

    Returns:
        The platform, dependency and interface hints of the capabilities the
        catalog knows, and the declared capabilities it does not know. A
        capability the catalog does not know adds no hint.
    """
    platform: list[str] = []
    dependencies: list[str] = []
    ui_items: list[str] = []
    unknown: list[str] = []

    for name in capabilities:
        info = CAPABILITY_CATALOG.get(name)

        if info is None:
            unknown.append(name)
            logger.debug("The capability %s is not in the catalog", name)
            continue

        _extend(platform, info.platform_hints)
        _extend(dependencies, info.dependency_hints)
        _extend(ui_items, info.ui_items)

    return CapabilityHints(
        platform=tuple(platform),
        dependencies=tuple(dependencies),
        ui_items=tuple(ui_items),
        unknown=tuple(unknown),
    )
