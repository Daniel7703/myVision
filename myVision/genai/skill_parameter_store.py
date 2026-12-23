"""Save and read the typed parameter values of a chat agent skill.

The values an admin saves for a skill live in a dedicated store inside the user
skills root, one file per skill, and never in the main configuration. Every
value is checked against the declaration of the skill before anything is
written, a write is atomic and leaves the previous file in place when it fails,
and the root that ships with Frigate is never written.

A reason this module returns names the parameter, never the value, and nothing
here reads or returns a `SKILL.md` body, a script, a secret or a path of the
config root.
"""

import json
import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from myVision.genai.agent_skills import (
    Skill,
    SkillParameter,
    SkillParameterError,
    _inside,
    user_skills_dir,
    validate_parameter_value,
    validate_parameter_values,
)

logger = logging.getLogger(__name__)

# The directory of the store, inside the user skills root. It starts with a dot
# so the skill scan never reads it as a skill.
PARAMS_DIRNAME = ".params"

# The version of the document the store writes.
PARAMS_FORMAT = 1

# The name of a skill is a single directory name, so it is also the name of its
# file in the store.
SKILL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# A document larger than this is refused instead of being written or read.
MAX_PARAMS_DOCUMENT_BYTES = 65536

# The codes that mean the request itself is wrong, and not the disk.
INVALID_CODES = frozenset({"invalid", "invalid_name", "outside_root", "too_large"})


class SkillParameterStoreError(Exception):
    """A rejected or failed parameter read or write.

    Attributes:
        code: A stable error code for tests and API responses.
    """

    def __init__(self, message: str, *, code: str = "invalid") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class SavedParameters:
    """What a successful write left on disk.

    Attributes:
        name: The skill name.
        path: The file that holds the saved values.
        size: The size of that file in bytes.
        names: The names of the parameters that are saved.
    """

    name: str
    path: Path
    size: int
    names: tuple[str, ...]


def validate_skill_name(name: Any) -> str:
    """Return a skill name that can be a file name in the store.

    Args:
        name: The requested name.

    Returns:
        The validated name.

    Raises:
        SkillParameterStoreError: If the name is missing, too long, or holds
            anything but letters, numbers, hyphens and underscores. A name that
            walks out of the root with `..`, a separator or a leading dot never
            reaches the file system.
    """
    if not isinstance(name, str) or not SKILL_NAME_PATTERN.fullmatch(name):
        raise SkillParameterStoreError(
            "The skill name must be a plain name of letters, numbers, hyphens "
            "and underscores",
            code="invalid_name",
        )

    return name


def store_root(skill: Skill) -> Path:
    """Return the root that holds the saved values of a skill.

    Args:
        skill: The validated skill.

    Returns:
        The user root the skill was found in, or the default user root for a
        skill that ships with Frigate. The builtin root is never written.
    """
    return skill.root if skill.source == "user" else user_skills_dir()


def params_path(root: Path, name: str) -> Path:
    """Return the file that holds the saved values of one skill.

    Args:
        root: The user skills root the file has to stay inside.
        name: The skill name.

    Returns:
        The path of the file, whether or not it exists.

    Raises:
        SkillParameterStoreError: If the name is not a plain name, or if the
            file resolves outside the root, including through a symbolic link.
    """
    path = Path(root) / PARAMS_DIRNAME / f"{validate_skill_name(name)}.json"

    if not _inside(Path(root), path):
        raise SkillParameterStoreError(
            "The parameter store of the skill resolves outside the user skills root",
            code="outside_root",
        )

    return path


def _reject_constant(name: str) -> Any:
    """Refuse a JSON constant that is not a value a skill can receive."""
    raise ValueError(f"{name} is not a value the store can hold")


def read_parameter_values(name: str, *, root: Path | None = None) -> dict[str, Any]:
    """Return the values that were saved for one skill.

    Args:
        name: The skill name.
        root: The user skills root to read, or None for the default one.

    Returns:
        The saved values, or an empty mapping when nothing was saved.

    Raises:
        SkillParameterStoreError: If the name is not valid, the file resolves
            outside the root, or the file cannot be read or does not hold a
            document this version writes.
    """
    base = Path(root) if root is not None else user_skills_dir()
    path = params_path(base, name)

    if not path.is_file():
        return {}

    try:
        size = path.stat().st_size
    except OSError as err:
        raise SkillParameterStoreError(
            "The saved parameters could not be read", code="read_failed"
        ) from err

    if size > MAX_PARAMS_DOCUMENT_BYTES:
        raise SkillParameterStoreError(
            f"The saved parameters must be at most {MAX_PARAMS_DOCUMENT_BYTES} bytes",
            code="too_large",
        )

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as err:
        raise SkillParameterStoreError(
            "The saved parameters could not be read", code="read_failed"
        ) from err
    except UnicodeDecodeError as err:
        raise SkillParameterStoreError(
            "The saved parameters are not valid JSON", code="invalid"
        ) from err

    try:
        document = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as err:
        raise SkillParameterStoreError(
            "The saved parameters are not valid JSON", code="invalid"
        ) from err

    version = document.get("version") if isinstance(document, dict) else None
    values = document.get("values") if isinstance(document, dict) else None

    if (
        isinstance(version, bool)
        or not isinstance(version, int)
        or version != PARAMS_FORMAT
        or not isinstance(values, dict)
    ):
        raise SkillParameterStoreError(
            "The saved parameters have a format this version does not read",
            code="invalid",
        )

    return dict(values)


def _declared(skill: Skill) -> dict[str, SkillParameter]:
    """Return the declarations of a skill, keyed by parameter name."""
    return {parameter.name: parameter for parameter in skill.parameters}


def _document(skill: Skill, values: Mapping[str, Any]) -> str:
    """Return the document that holds the saved values of a skill.

    Args:
        skill: The skill whose declaration orders the values.
        values: The validated values.

    Returns:
        The document to write.

    Raises:
        SkillParameterStoreError: If a value cannot be stored as JSON, or the
            document is larger than the store accepts.
    """
    ordered = {
        parameter.name: values[parameter.name]
        for parameter in skill.parameters
        if parameter.name in values
    }

    try:
        document = (
            json.dumps(
                {"version": PARAMS_FORMAT, "values": ordered},
                ensure_ascii=False,
                allow_nan=False,
                indent=2,
            )
            + "\n"
        )
        size = len(document.encode("utf-8"))
    except (TypeError, ValueError) as err:
        raise SkillParameterStoreError(
            "The parameter values could not be stored", code="invalid"
        ) from err

    if size > MAX_PARAMS_DOCUMENT_BYTES:
        raise SkillParameterStoreError(
            f"The saved parameters must be at most {MAX_PARAMS_DOCUMENT_BYTES} bytes",
            code="too_large",
        )

    return document


def _unlink_quietly(path: Path) -> None:
    """Remove a temporary file without masking the original failure."""
    try:
        path.unlink()
    except OSError:
        pass


def _remove_directory_quietly(directory: Path) -> None:
    """Remove a directory this write created, without masking a failure."""
    try:
        directory.rmdir()
    except OSError:
        pass


def _missing_directories(directory: Path) -> list[Path]:
    """Return the directories a write has to create, deepest first.

    Args:
        directory: The directory the file is written into.

    Returns:
        Every directory from `directory` up to the first one that exists.
    """
    missing: list[Path] = []
    current = directory

    while not current.exists() and current.parent != current:
        missing.append(current)
        current = current.parent

    return missing


def _atomic_write(root: Path, target: Path, document: str) -> None:
    """Write the document through a temporary file in the same directory.

    Args:
        root: The root the target has to stay inside.
        target: The file to replace.
        document: The complete file content.

    Raises:
        SkillParameterStoreError: If the target escapes the root, the directory
            cannot be created, or the write or the replace fails. The previous
            file stays in place, no temporary file is left behind and every
            directory this write created is removed again.
    """
    if not _inside(root, target):
        raise SkillParameterStoreError(
            "The parameter store of the skill resolves outside the user skills root",
            code="outside_root",
        )

    directory = target.parent
    created = _missing_directories(directory)

    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        for missing in created:
            _remove_directory_quietly(missing)

        raise SkillParameterStoreError(
            "The parameter store directory could not be created",
            code="write_failed",
        ) from err

    temporary = directory / f".{target.name}.tmp-{uuid4().hex}"

    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(document)
            handle.flush()
            os.fsync(handle.fileno())

        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    except OSError as err:
        _unlink_quietly(temporary)

        for missing in created:
            _remove_directory_quietly(missing)

        raise SkillParameterStoreError(
            "The parameter values could not be written", code="write_failed"
        ) from err


def write_parameter_values(
    skill: Skill, submitted: Mapping[str, Any], *, root: Path | None = None
) -> SavedParameters:
    """Validate submitted values against a declaration and save them.

    The submitted values are merged over the values that are already saved: a
    parameter the request leaves out keeps its saved value, and a value of None
    removes the saved value of that parameter so its declared default applies
    again. Everything is validated before anything is written, so a refused
    value leaves the store exactly as it was.

    Args:
        skill: The skill whose declaration the values have to match.
        submitted: The submitted values, keyed by parameter name.
        root: The user skills root to write, or None for the root of the skill.

    Returns:
        What was written.

    Raises:
        SkillParameterError: If a name is not declared, a value does not match
            its declaration, or a required parameter has neither a saved value
            nor a default. The message names the parameter and never repeats a
            value.
        SkillParameterStoreError: If the store cannot be read or written.
    """
    declared = _declared(skill)
    base = Path(root) if root is not None else store_root(skill)
    path = params_path(base, skill.name)
    existing = read_parameter_values(skill.name, root=base)
    merged = {name: value for name, value in existing.items() if name in declared}

    for name, value in submitted.items():
        if not isinstance(name, str) or name not in declared:
            raise SkillParameterError(
                f"The skill {skill.name} does not declare a parameter named {name!r}",
                parameter=str(name),
            )

        if value is None:
            merged.pop(name, None)
            continue

        merged[name] = validate_parameter_value(declared[name], value)

    # The saved set has to satisfy the declaration on its own, so a required
    # parameter without a value and without a default is refused here instead
    # of failing every later request.
    validate_parameter_values(skill, merged)

    document = _document(skill, merged)
    _atomic_write(base, path, document)

    logger.debug(
        "Saved the parameters %s of the skill %s",
        ", ".join(sorted(merged)) or "none",
        skill.name,
    )

    return SavedParameters(
        name=skill.name,
        path=path,
        size=len(document.encode("utf-8")),
        names=tuple(sorted(merged)),
    )
