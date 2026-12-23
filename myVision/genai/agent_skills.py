"""Runtime skills for the chat agent: discovery, validation and filtering.

A skill is a directory that holds a `SKILL.md` file whose front matter names it
and says when to use it. Frigate owns the format. The agent harness mounts a
dedicated skills directory and reads the same layout, but Frigate is what
validates a skill and decides which skills a run may see.

The scan mirrors the layout rules of the harness so both sides see the same
skill names: a directory that holds a `SKILL.md` is a skill and everything
below it is private to that skill, dot directories and build output are
skipped, and the first root that provides a name wins.

The front matter may also declare the optional `version`, `parameters` and
`capabilities` fields. A skill that declares runtime capabilities is a process
skill and is carried by the executable skill runtime; a skill that declares
none stays a prompt skill. Fields Frigate does not know are ignored, and an
invalid optional declaration fails only that one skill.
"""

import logging
import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from myVision.const import CONFIG_DIR

logger = logging.getLogger(__name__)

SKILL_FILENAME = "SKILL.md"
FRONT_MATTER_FENCE = "---"

# Directories that never hold a skill. Mirrors the scan of the harness.
SKIP_DIRS = frozenset({"output", "temp", "assets", "node_modules"})

SkillSource = Literal["builtin", "user"]
SkillKind = Literal["prompt", "process"]

# The optional front matter fields that extend the manifest.
VERSION_FIELD = "version"
PARAMETERS_FIELD = "parameters"
CAPABILITIES_FIELD = "capabilities"

# The parameter types a skill may declare.
PARAMETER_TYPES = frozenset(
    {"string", "integer", "number", "boolean", "array", "object"}
)

# How a parameter type is named in a readable reason.
TYPE_LABELS = {
    "string": "text",
    "integer": "an integer",
    "number": "a number",
    "boolean": "true or false",
    "array": "a list",
    "object": "an object",
}

PARAMETER_NAME_MAX_LENGTH = 64
PARAMETER_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")

# A version identifier is one to four numeric components, with an optional
# pre-release and build suffix, for example 1, 1.2, 2.0.0 or 1.0.0-rc.1.
VERSION_PATTERN = re.compile(
    r"^\d+(?:\.\d+){0,3}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)


class SkillError(Exception):
    """A skill directory that does not follow the format."""


class SkillParameterError(Exception):
    """A parameter value that does not match its declaration.

    Attributes:
        parameter: The name of the parameter that was rejected.
    """

    def __init__(self, message: str, *, parameter: str | None = None) -> None:
        super().__init__(message)
        self.parameter = parameter


@dataclass(frozen=True)
class SkillRoot:
    """A directory that is scanned for skills.

    Attributes:
        path: The directory to scan.
        source: Whether the directory ships with Frigate or belongs to the user.
    """

    path: Path
    source: SkillSource


@dataclass(frozen=True)
class SkillParameter:
    """One typed parameter a skill declares in its front matter.

    Attributes:
        name: The parameter name, which is the key of its value.
        type: One of `PARAMETER_TYPES`.
        required: Whether a value has to be provided.
        description: What the parameter is for, when the skill says so.
        default: The value used when none was provided. None means the skill
            declared no default.
        choices: The allowed values, when the skill constrains the value.
        minimum: The lowest allowed number, for integer and number parameters.
        maximum: The highest allowed number, for integer and number parameters.
        min_length: The shortest allowed string or array.
        max_length: The longest allowed string or array.
        items: The type every element of an array parameter has to have.
    """

    name: str
    type: str
    required: bool
    description: str = ""
    default: Any = None
    choices: tuple[Any, ...] | None = None
    minimum: float | None = None
    maximum: float | None = None
    min_length: int | None = None
    max_length: int | None = None
    items: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return the declaration in the shape the admin API returns."""
        payload: dict[str, Any] = {
            "name": self.name,
            "type": self.type,
            "required": self.required,
            "description": self.description,
            "default": self.default,
            "choices": list(self.choices) if self.choices is not None else None,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "min_length": self.min_length,
            "max_length": self.max_length,
            "items": self.items,
        }
        return payload


@dataclass(frozen=True)
class Skill:
    """One validated skill.

    Attributes:
        name: The skill name, which is the name of its directory.
        description: What the skill is for, from the front matter.
        path: The `SKILL.md` file of the skill.
        root: The root the skill was found in.
        source: Whether the skill ships with Frigate or belongs to the user.
        version: The declared version, when the skill declares one.
        parameters: The typed parameters the skill declares.
        capabilities: The runtime capabilities the skill declares. A skill that
            declares at least one is a process skill.
    """

    name: str
    description: str
    path: Path
    root: Path
    source: SkillSource
    version: str | None = None
    parameters: tuple[SkillParameter, ...] = ()
    capabilities: tuple[str, ...] = ()

    @property
    def kind(self) -> SkillKind:
        """Return whether the skill is a prompt skill or a process skill."""
        return "process" if self.capabilities else "prompt"

    @property
    def directory(self) -> Path:
        """Return the directory that holds the skill."""
        return self.path.parent


@dataclass(frozen=True)
class SkillProblem:
    """A directory that could not be loaded as a skill.

    Attributes:
        path: The directory that was skipped.
        reason: Why it was skipped, for the log and for the user.
    """

    path: Path
    reason: str


@dataclass
class SkillSet:
    """What a scan found.

    Attributes:
        skills: The validated skills, in the order they were found.
        problems: The directories that were skipped, and why.
    """

    skills: list[Skill] = field(default_factory=list)
    problems: list[SkillProblem] = field(default_factory=list)

    def names(self) -> list[str]:
        """Return the names of the validated skills.

        Returns:
            The skill names, in the order they were found.
        """
        return [skill.name for skill in self.skills]


def builtin_skills_dir() -> Path:
    """Return the skills directory that ships with Frigate.

    Returns:
        The `skills` directory at the root of the repository.
    """
    return Path(__file__).resolve().parents[2] / "skills"


def user_skills_dir() -> Path:
    """Return the dedicated skills directory of the config directory.

    Returns:
        The `chat_skills` directory inside the config directory. It is a
        dedicated directory on purpose: the config root itself holds the JWT
        secret and the database and is never handed to the agent.
    """
    return Path(CONFIG_DIR) / "chat_skills"


def default_roots() -> tuple[SkillRoot, ...]:
    """Return the roots to scan, highest priority first.

    Returns:
        The user root followed by the root that ships with Frigate, so a user
        skill shadows a built-in skill of the same name.
    """
    return (
        SkillRoot(user_skills_dir(), "user"),
        SkillRoot(builtin_skills_dir(), "builtin"),
    )


def _inside(root: Path, path: Path) -> bool:
    """Return whether a path stays inside a root, following symlinks."""
    try:
        resolved_root = root.resolve()
        resolved_path = path.resolve()
    except OSError:
        return False

    return resolved_path == resolved_root or resolved_root in resolved_path.parents


def skill_dir(root: Path, name: str) -> Path:
    """Return the directory of a named skill inside a root.

    Args:
        root: The skills root the name has to stay inside.
        name: The skill name, which is a single directory name.

    Returns:
        The directory that holds the skill.

    Raises:
        SkillError: If the name is not a plain directory name, or if it
            resolves outside the root.
    """
    if (
        not name
        or name in {".", ".."}
        or name.startswith(".")
        or "/" in name
        or "\\" in name
        or os.path.isabs(name)
    ):
        raise SkillError(f"{name!r} is not a skill name")

    directory = root / name

    if not _inside(root, directory):
        raise SkillError(f"The skill {name} resolves outside {root}")

    return directory


def parse_front_matter(text: str) -> dict[str, Any]:
    """Parse the YAML front matter of a skill file.

    Args:
        text: The whole content of a `SKILL.md` file.

    Returns:
        The front matter mapping.

    Raises:
        SkillError: If the file has no front matter, if it is never closed, if
            it is not valid YAML, or if it is not a mapping.
    """
    lines = text.splitlines()

    if not lines or lines[0].strip() != FRONT_MATTER_FENCE:
        raise SkillError(f"the file must start with {FRONT_MATTER_FENCE}")

    end: int | None = None

    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == FRONT_MATTER_FENCE:
            end = index
            break

    if end is None:
        raise SkillError(f"the front matter is never closed with {FRONT_MATTER_FENCE}")

    try:
        loaded = YAML(typ="safe").load("\n".join(lines[1:end]))
    except YAMLError as err:
        raise SkillError(f"the front matter is not valid YAML: {err}") from err

    if not isinstance(loaded, dict):
        raise SkillError("the front matter must be a mapping")

    return loaded


def _required_text(front_matter: dict[str, Any], key: str, path: Path) -> str:
    """Return a front matter field that has to be non-empty text.

    Args:
        front_matter: The parsed front matter.
        key: The field to read.
        path: The file the front matter came from, for the message.

    Returns:
        The stripped value of the field.

    Raises:
        SkillError: If the field is missing or is not non-empty text.
    """
    value = front_matter.get(key)

    if not isinstance(value, str) or not value.strip():
        raise SkillError(f"{path} has no {key} in its front matter")

    return value.strip()


def _parse_version(front_matter: Mapping[str, Any]) -> str | None:
    """Return the version a skill declares, when it declares one.

    Args:
        front_matter: The parsed front matter.

    Returns:
        The version identifier, or None when the field is absent.

    Raises:
        SkillError: If the field is present but is not a version identifier.
    """
    if VERSION_FIELD not in front_matter:
        return None

    value = front_matter[VERSION_FIELD]

    # An unquoted `version: 1.2` is a YAML number, which cannot round trip
    # without losing what the author wrote, so only a quoted string is accepted.
    if not isinstance(value, str) or not VERSION_PATTERN.fullmatch(value.strip()):
        raise SkillError(
            f"the {VERSION_FIELD} field must be a quoted version identifier, "
            "for example '1.2.0'"
        )

    return value.strip()


def _parse_capabilities(front_matter: Mapping[str, Any]) -> tuple[str, ...]:
    """Return the runtime capabilities a skill declares.

    Args:
        front_matter: The parsed front matter.

    Returns:
        The declared capability names, in declaration order. A skill that
        declares at least one is a process skill.

    Raises:
        SkillError: If the field is present but is not a list of at least one
            capability name.
    """
    if CAPABILITIES_FIELD not in front_matter:
        return ()

    value = front_matter[CAPABILITIES_FIELD]

    if not isinstance(value, list) or not value:
        raise SkillError(
            f"the {CAPABILITIES_FIELD} field must be a list of capability names"
        )

    names: list[str] = []

    for entry in value:
        if not isinstance(entry, str) or not entry.strip():
            raise SkillError(
                f"the {CAPABILITIES_FIELD} field must only contain capability names"
            )

        name = entry.strip()

        if name in names:
            raise SkillError(
                f"the {CAPABILITIES_FIELD} field lists the same capability twice"
            )

        names.append(name)

    return tuple(names)


def _optional_number(
    entry: Mapping[str, Any], field_name: str, name: str, *, allowed: bool
) -> float | None:
    """Return an optional numeric constraint of a parameter declaration.

    Args:
        entry: The parameter declaration.
        field_name: The constraint to read.
        name: The parameter name, for the message.
        allowed: Whether the declared type supports this constraint.

    Returns:
        The constraint, or None when it is absent.

    Raises:
        SkillError: If the constraint is present but unsupported or not a
            finite number.
    """
    if field_name not in entry or entry[field_name] is None:
        return None

    if not allowed:
        raise SkillError(
            f"the parameter {name!r} declares {field_name}, "
            "which its type does not support"
        )

    value = entry[field_name]

    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise SkillError(
            f"the parameter {name!r} declares a {field_name} that is not a number"
        )

    return float(value)


def _optional_length(
    entry: Mapping[str, Any], field_name: str, name: str, *, allowed: bool
) -> int | None:
    """Return an optional length constraint of a parameter declaration.

    Args:
        entry: The parameter declaration.
        field_name: The constraint to read.
        name: The parameter name, for the message.
        allowed: Whether the declared type supports this constraint.

    Returns:
        The constraint, or None when it is absent.

    Raises:
        SkillError: If the constraint is present but unsupported or not a
            length.
    """
    if field_name not in entry or entry[field_name] is None:
        return None

    if not allowed:
        raise SkillError(
            f"the parameter {name!r} declares {field_name}, "
            "which its type does not support"
        )

    value = entry[field_name]

    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SkillError(
            f"the parameter {name!r} declares a {field_name} that is not a length"
        )

    return value


def _optional_items(
    entry: Mapping[str, Any], name: str, *, allowed: bool
) -> str | None:
    """Return the element type an array parameter declares.

    Args:
        entry: The parameter declaration.
        name: The parameter name, for the message.
        allowed: Whether the declared type supports this constraint.

    Returns:
        The element type, or None when it is absent.

    Raises:
        SkillError: If the element type is present but unsupported or unknown.
    """
    if "items" not in entry or entry["items"] is None:
        return None

    if not allowed:
        raise SkillError(
            f"the parameter {name!r} declares items, which its type does not support"
        )

    value = entry["items"]

    if not isinstance(value, str) or value not in PARAMETER_TYPES:
        raise SkillError(
            f"the parameter {name!r} declares an items type that is not supported"
        )

    return value


def _optional_choices(
    entry: Mapping[str, Any], name: str, parameter: SkillParameter
) -> tuple[Any, ...] | None:
    """Return the values a parameter declaration allows.

    Args:
        entry: The parameter declaration.
        name: The parameter name, for the message.
        parameter: The declaration the choices have to match.

    Returns:
        The allowed values, or None when the declaration constrains nothing.

    Raises:
        SkillError: If the choices are not a list of at least one value that
            matches the declared type.
    """
    if "choices" not in entry or entry["choices"] is None:
        return None

    value = entry["choices"]

    if not isinstance(value, list) or not value:
        raise SkillError(
            f"the parameter {name!r} declares choices that are not a list of values"
        )

    for choice in value:
        try:
            _check_value(parameter, choice)
        except SkillParameterError as err:
            raise SkillError(
                f"the parameter {name!r} declares a choice that does not match its type"
            ) from err

    return tuple(value)


def _parse_parameter(entry: Any, declared: set[str]) -> SkillParameter:
    """Return one validated parameter declaration.

    Args:
        entry: One entry of the `parameters` field.
        declared: The names that were already declared by this skill.

    Returns:
        The validated declaration.

    Raises:
        SkillError: If the declaration is not a mapping, or if the name, type,
            required flag, constraints or default are not valid.
    """
    if not isinstance(entry, dict):
        raise SkillError(
            f"the {PARAMETERS_FIELD} field must only contain parameter declarations"
        )

    raw_name = entry.get("name")

    if not isinstance(raw_name, str) or not raw_name.strip():
        raise SkillError("a parameter declaration has no name")

    name = raw_name.strip()

    if len(name) > PARAMETER_NAME_MAX_LENGTH or not PARAMETER_NAME_PATTERN.fullmatch(
        name
    ):
        raise SkillError("a parameter declaration has a name that is not an identifier")

    if name in declared:
        raise SkillError(f"the parameter {name!r} is declared more than once")

    declared_type = entry.get("type")

    if not isinstance(declared_type, str) or declared_type not in PARAMETER_TYPES:
        raise SkillError(
            f"the parameter {name!r} declares a type that is not supported"
        )

    required = entry.get("required")

    if not isinstance(required, bool):
        raise SkillError(f"the parameter {name!r} does not say whether it is required")

    description = entry.get("description", "")

    if not isinstance(description, str):
        raise SkillError(
            f"the parameter {name!r} declares a description that is not text"
        )

    numeric = declared_type in ("integer", "number")
    sized = declared_type in ("string", "array")
    minimum = _optional_number(entry, "minimum", name, allowed=numeric)
    maximum = _optional_number(entry, "maximum", name, allowed=numeric)
    min_length = _optional_length(entry, "min_length", name, allowed=sized)
    max_length = _optional_length(entry, "max_length", name, allowed=sized)
    items = _optional_items(entry, name, allowed=declared_type == "array")

    if minimum is not None and maximum is not None and minimum > maximum:
        raise SkillError(f"the parameter {name!r} declares a minimum above its maximum")

    if min_length is not None and max_length is not None and min_length > max_length:
        raise SkillError(
            f"the parameter {name!r} declares a minimum length above its maximum length"
        )

    base = SkillParameter(
        name=name,
        type=declared_type,
        required=required,
        description=description.strip(),
        minimum=minimum,
        maximum=maximum,
        min_length=min_length,
        max_length=max_length,
        items=items,
    )
    choices = _optional_choices(entry, name, base)
    parameter = SkillParameter(
        name=name,
        type=declared_type,
        required=required,
        description=base.description,
        default=entry.get("default"),
        choices=choices,
        minimum=minimum,
        maximum=maximum,
        min_length=min_length,
        max_length=max_length,
        items=items,
    )

    if parameter.default is not None:
        try:
            _check_value(parameter, parameter.default)
        except SkillParameterError as err:
            raise SkillError(
                f"the default of the parameter {name!r} does not match its declaration"
            ) from err

    return parameter


def _parse_parameters(front_matter: Mapping[str, Any]) -> tuple[SkillParameter, ...]:
    """Return the typed parameters a skill declares.

    Args:
        front_matter: The parsed front matter.

    Returns:
        The validated declarations, in declaration order.

    Raises:
        SkillError: If the field is present but is not a list of valid
            parameter declarations.
    """
    if PARAMETERS_FIELD not in front_matter:
        return ()

    value = front_matter[PARAMETERS_FIELD]

    if not isinstance(value, list):
        raise SkillError(
            f"the {PARAMETERS_FIELD} field must be a list of parameter declarations"
        )

    parameters: list[SkillParameter] = []
    declared: set[str] = set()

    for entry in value:
        parameter = _parse_parameter(entry, declared)
        declared.add(parameter.name)
        parameters.append(parameter)

    return tuple(parameters)


def _matches_type(type_name: str, value: Any) -> bool:
    """Return whether a value has a declared parameter type."""
    if type_name == "string":
        return isinstance(value, str)

    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)

    if type_name == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )

    if type_name == "boolean":
        return isinstance(value, bool)

    if type_name == "array":
        return isinstance(value, list)

    if type_name == "object":
        return isinstance(value, dict)

    return False


def _same_value(left: Any, right: Any) -> bool:
    """Return whether two declared values are the same value.

    A boolean is never the same value as a number, so `true` cannot satisfy a
    choice of `1`, while an integer and a float of the same magnitude can.
    """
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right

    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return float(left) == float(right)

    return bool(left == right)


def _check_value(parameter: SkillParameter, value: Any) -> None:
    """Raise when a value does not match a parameter declaration.

    Args:
        parameter: The declaration to check against.
        value: The value to check.

    Raises:
        SkillParameterError: If the value has the wrong type or breaks a
            declared constraint. The message names the parameter and never
            repeats the value.
    """
    name = parameter.name

    if not _matches_type(parameter.type, value):
        raise SkillParameterError(
            f"The parameter {name!r} must be {TYPE_LABELS[parameter.type]}",
            parameter=name,
        )

    if parameter.choices is not None and not any(
        _same_value(value, choice) for choice in parameter.choices
    ):
        raise SkillParameterError(
            f"The parameter {name!r} must be one of the declared choices",
            parameter=name,
        )

    if parameter.type in ("integer", "number"):
        if parameter.minimum is not None and value < parameter.minimum:
            raise SkillParameterError(
                f"The parameter {name!r} must be at least {parameter.minimum:g}",
                parameter=name,
            )

        if parameter.maximum is not None and value > parameter.maximum:
            raise SkillParameterError(
                f"The parameter {name!r} must be at most {parameter.maximum:g}",
                parameter=name,
            )

    if parameter.type in ("string", "array"):
        if parameter.min_length is not None and len(value) < parameter.min_length:
            raise SkillParameterError(
                f"The parameter {name!r} must have at least "
                f"{parameter.min_length} entries",
                parameter=name,
            )

        if parameter.max_length is not None and len(value) > parameter.max_length:
            raise SkillParameterError(
                f"The parameter {name!r} must have at most "
                f"{parameter.max_length} entries",
                parameter=name,
            )

    if parameter.type == "array" and parameter.items is not None:
        for item in value:
            if not _matches_type(parameter.items, item):
                raise SkillParameterError(
                    f"Every entry of the parameter {name!r} must be "
                    f"{TYPE_LABELS[parameter.items]}",
                    parameter=name,
                )


def validate_parameter_value(parameter: SkillParameter, value: Any) -> Any:
    """Return a value that matches a parameter declaration.

    Args:
        parameter: The declaration to check against.
        value: The value to check.

    Returns:
        The value, unchanged.

    Raises:
        SkillParameterError: If the value does not match the declaration.
    """
    _check_value(parameter, value)
    return value


def validate_parameter_values(
    skill: Skill, values: Mapping[str, Any]
) -> dict[str, Any]:
    """Return the parameter values a request carries for a skill.

    Args:
        skill: The skill whose declarations are used.
        values: The saved values, keyed by parameter name.

    Returns:
        The values to send: a saved value that matches its declaration, or the
        declared default when nothing was saved. An optional parameter without
        a default is left out.

    Raises:
        SkillParameterError: If a value is not declared, does not match its
            declaration, or a required parameter has neither a saved value nor
            a default.
    """
    declared = {parameter.name for parameter in skill.parameters}

    for name in values:
        if name not in declared:
            raise SkillParameterError(
                f"The skill {skill.name} does not declare a parameter named {name!r}",
                parameter=name,
            )

    resolved: dict[str, Any] = {}

    for parameter in skill.parameters:
        value = values.get(parameter.name)

        if value is not None:
            resolved[parameter.name] = validate_parameter_value(parameter, value)
        elif parameter.default is not None:
            resolved[parameter.name] = parameter.default
        elif parameter.required:
            raise SkillParameterError(
                f"The parameter {parameter.name!r} is required",
                parameter=parameter.name,
            )

    return resolved


def load_skill(directory: Path, *, root: Path, source: SkillSource) -> Skill:
    """Read and validate one skill directory.

    Args:
        directory: The directory that holds the `SKILL.md` file.
        root: The root the directory was found in.
        source: Whether the root ships with Frigate or belongs to the user.

    Returns:
        The validated skill. Its name is the name of the directory: the name in
        the front matter only has to be there.

    Raises:
        SkillError: If the file is missing, unreadable, does not follow the
            format, or declares an optional field that is not valid.
    """
    path = directory / SKILL_FILENAME

    if not path.is_file():
        raise SkillError(f"{directory} has no {SKILL_FILENAME}")

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise SkillError(f"{path} could not be read: {err}") from err

    front_matter = parse_front_matter(text)
    _required_text(front_matter, "name", path)
    description = _required_text(front_matter, "description", path)
    version = _parse_version(front_matter)
    parameters = _parse_parameters(front_matter)
    capabilities = _parse_capabilities(front_matter)

    return Skill(
        name=directory.name,
        description=description,
        path=path,
        root=root,
        source=source,
        version=version,
        parameters=parameters,
        capabilities=capabilities,
    )


def _scan(root: Path) -> tuple[list[Path], list[SkillProblem]]:
    """Return the skill directories of a root, in scan order.

    Args:
        root: The directory to scan.

    Returns:
        The directories that hold a `SKILL.md` file, and the directories that
        were skipped because they resolve outside the root.
    """
    found: list[Path] = []
    problems: list[SkillProblem] = []
    visited: set[Path] = set()

    def walk(directory: Path) -> None:
        try:
            resolved = directory.resolve()
        except OSError:
            return

        if resolved in visited:
            return

        visited.add(resolved)

        if (directory / SKILL_FILENAME).is_file():
            found.append(directory)
            # Everything below a skill belongs to that skill.
            return

        try:
            children = sorted(entry for entry in directory.iterdir() if entry.is_dir())
        except OSError:
            return

        for child in children:
            if child.name.startswith(".") or child.name in SKIP_DIRS:
                continue

            if not _inside(root, child):
                problems.append(
                    SkillProblem(child, "the directory resolves outside its root")
                )
                continue

            walk(child)

    if root.is_dir():
        walk(root)

    return found, problems


def discover_skills(
    roots: Sequence[SkillRoot] | None = None,
    *,
    enabled: Sequence[str] | None = None,
) -> SkillSet:
    """Scan the skill roots and return the skills a run may use.

    Nothing is cached: a skill that was added or removed is picked up by the
    next scan, which is the next run.

    Args:
        roots: The roots to scan, highest priority first. Defaults to
            `default_roots`.
        enabled: The skill names to keep. None or an empty sequence keeps every
            skill that was found.

    Returns:
        The validated skills and the directories that were skipped. A skill
        that does not follow the format is skipped with a problem instead of
        breaking the whole scan, so one bad file cannot take chat down.
    """
    if roots is None:
        roots = default_roots()

    result = SkillSet()
    wanted = set(enabled or ())
    taken: set[str] = set()

    for root in roots:
        directories, problems = _scan(root.path)
        result.problems.extend(problems)

        for directory in directories:
            name = directory.name

            if name in taken:
                logger.debug(
                    "The skill %s in %s is already provided, skipping it",
                    name,
                    directory,
                )
                continue

            # The first root that provides a name owns it, even when the skill
            # turns out to be broken: a later root must not silently replace it.
            taken.add(name)

            try:
                skill = load_skill(directory, root=root.path, source=root.source)
            except SkillError as err:
                result.problems.append(SkillProblem(directory, str(err)))
                logger.warning("Skipping the skill in %s: %s", directory, err)
                continue

            if wanted and skill.name not in wanted:
                continue

            result.skills.append(skill)

    return result
