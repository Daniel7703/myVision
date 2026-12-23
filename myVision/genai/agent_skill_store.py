"""Create, update and delete user-authored chat agent skills.

The chat agent owns a small write surface for skills. This module validates
the inputs, generates the front matter and writes exactly one `SKILL.md` per
skill under the user root. The builtin root is read-only, writes are atomic,
and every mutation leaves the previous file in place when it fails.

A skill written here is always a prompt skill: a capability declaration, an
argument that would add a file or an entry point, and a body that is an
executable script are refused, so the agent write tools can never turn a skill
into a process skill.
"""

import json
import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from ruamel.yaml import YAML

from myVision.genai.agent_skills import (
    CAPABILITIES_FIELD,
    FRONT_MATTER_FENCE,
    PARAMETERS_FIELD,
    SKILL_FILENAME,
    VERSION_FIELD,
    SkillError,
    _inside,
    builtin_skills_dir,
    parse_front_matter,
    skill_dir,
    user_skills_dir,
)

logger = logging.getLogger(__name__)

SKILL_NAME_MAX_LENGTH = 64
SKILL_DESCRIPTION_MAX_LENGTH = 500
SKILL_BODY_MAX_BYTES = 65536
SKILL_DOCUMENT_MAX_BYTES = 131072
SKILL_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9_-]+$")

# The arguments a prompt skill write accepts. Anything else is refused instead
# of ignored, so an attempt to declare capabilities or to add an entry point
# fails with a readable error and leaves the disk untouched.
SKILL_WRITE_ARGUMENTS = frozenset({"name", "description", "body"})
SKILL_DELETE_ARGUMENTS = frozenset({"name"})

# A line that declares the runtime capability field of the manifest.
CAPABILITY_DECLARATION = re.compile(
    r"^[ \t]*(?:-[ \t]+)?capabilities[ \t]*:", re.MULTILINE
)

# A body that opens with a shebang is an executable script, not instructions.
SHEBANG = "#!"

# The directory a deployment keeps its artifacts and its registry in, inside
# the directory of a skill. It starts with a dot so nothing reads it as a skill.
DEPLOYMENT_DIRNAME = ".deploy"
REGISTRY_FILENAME = "registry.json"

SkillAction = Literal["create", "update", "delete"]


class SkillStoreError(Exception):
    """A rejected or failed skill mutation.

    Attributes:
        code: A stable error code for tests and tool results.
        field: The input field that caused the error, when one field is at
            fault.
    """

    def __init__(
        self, message: str, *, code: str = "invalid", field: str | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.field = field

    def as_result(self, action: str, name: Any) -> dict[str, Any]:
        """Return the structured tool result for this error."""
        return {
            "success": False,
            "action": action,
            "name": name,
            "error": str(self),
            "field": self.field,
            "code": self.code,
        }


@dataclass(frozen=True)
class SkillMutation:
    """The result of a successful skill mutation.

    Attributes:
        action: The completed action.
        name: The skill name.
        path: The directory that holds the skill.
    """

    action: SkillAction
    name: str
    path: Path


@dataclass(frozen=True)
class RegistryWrite:
    """The result of a successful deployment registry write.

    Attributes:
        name: The skill name.
        path: The registry file.
        size: The size of that file in bytes.
    """

    name: str
    path: Path
    size: int


def reject_unsupported_arguments(
    arguments: Mapping[str, Any], allowed: frozenset[str]
) -> None:
    """Reject an argument a prompt skill write does not accept.

    Args:
        arguments: The arguments of the tool call.
        allowed: The argument names the tool accepts.

    Raises:
        SkillStoreError: If an argument is not accepted. A skill written here
            stays a prompt skill, so a capability declaration, a parameter
            declaration or an entry point is refused instead of ignored.
    """
    for name in arguments:
        if name not in allowed:
            raise SkillStoreError(
                f"{name} is not a supported argument, because a skill written "
                "here stays a prompt skill",
                code="unsupported_argument",
                field=str(name),
            )


def _reject_capability_declaration(text: str, field_name: str) -> None:
    """Reject text that declares the runtime capability field.

    Args:
        text: The validated description or body.
        field_name: The input field the text came from.

    Raises:
        SkillStoreError: If the text declares capabilities.
    """
    if CAPABILITY_DECLARATION.search(text):
        raise SkillStoreError(
            f"{field_name} must not declare capabilities, because a skill "
            "written here stays a prompt skill",
            code="capability_declaration",
            field=field_name,
        )


def validate_skill_name(name: Any) -> str:
    """Validate a skill name.

    Args:
        name: The requested name.

    Returns:
        The validated name.

    Raises:
        SkillStoreError: If the name is missing, too long, or contains
            characters that are not allowed in a directory name.
    """
    if not isinstance(name, str) or not name:
        raise SkillStoreError("name is required", field="name")

    if len(name) > SKILL_NAME_MAX_LENGTH:
        raise SkillStoreError(
            f"name must be at most {SKILL_NAME_MAX_LENGTH} characters",
            field="name",
        )

    if not SKILL_NAME_PATTERN.fullmatch(name):
        raise SkillStoreError(
            "name may only contain letters, numbers, hyphens and underscores",
            field="name",
        )

    return name


def validate_skill_description(description: Any) -> str:
    """Validate and normalize a skill description.

    Args:
        description: The requested description.

    Returns:
        The trimmed description.

    Raises:
        SkillStoreError: If the description is missing, too long, contains a NUL
            character, or declares capabilities.
    """
    if not isinstance(description, str):
        raise SkillStoreError("description is required", field="description")

    cleaned = description.strip()

    if not cleaned:
        raise SkillStoreError("description is required", field="description")

    if "\x00" in cleaned:
        raise SkillStoreError(
            "description must not contain NUL characters", field="description"
        )

    if len(cleaned) > SKILL_DESCRIPTION_MAX_LENGTH:
        raise SkillStoreError(
            f"description must be at most {SKILL_DESCRIPTION_MAX_LENGTH} characters",
            field="description",
        )

    _reject_capability_declaration(cleaned, "description")

    return cleaned


def validate_skill_body(body: Any) -> str:
    """Validate and normalize the body of a skill.

    Args:
        body: The requested body, without front matter.

    Returns:
        The trimmed body.

    Raises:
        SkillStoreError: If the body is missing, too large, contains a NUL
            character, opens with a shebang, or declares capabilities.
    """
    if not isinstance(body, str):
        raise SkillStoreError("body is required", field="body")

    cleaned = body.strip()

    if not cleaned:
        raise SkillStoreError("body is required", field="body")

    if "\x00" in cleaned:
        raise SkillStoreError("body must not contain NUL characters", field="body")

    if len(cleaned.encode("utf-8")) > SKILL_BODY_MAX_BYTES:
        raise SkillStoreError(
            f"body must be at most {SKILL_BODY_MAX_BYTES} bytes", field="body"
        )

    if cleaned.startswith(SHEBANG):
        raise SkillStoreError(
            "body must not start with a shebang, because a skill written here "
            "stays a prompt skill",
            code="executable_content",
            field="body",
        )

    _reject_capability_declaration(cleaned, "body")

    return cleaned


def build_skill_document(name: str, description: str, body: str) -> str:
    """Build the complete `SKILL.md` content.

    The front matter is generated from validated values so a description
    containing YAML syntax is always quoted or block-encoded correctly. The
    body is stored as plain UTF-8 text.

    Args:
        name: The validated skill name.
        description: The validated description.
        body: The validated body.

    Returns:
        The document to write.

    Raises:
        SkillStoreError: If the final document exceeds the size limit.
    """
    yaml = YAML()
    yaml.default_flow_style = False
    yaml.allow_unicode = True
    stream = StringIO()
    yaml.dump({"name": name, "description": description}, stream)
    front_matter = stream.getvalue().rstrip("\n")

    document = f"{FRONT_MATTER_FENCE}\n{front_matter}\n{FRONT_MATTER_FENCE}\n\n{body}\n"

    if len(document.encode("utf-8")) > SKILL_DOCUMENT_MAX_BYTES:
        raise SkillStoreError(
            f"{SKILL_FILENAME} must be at most {SKILL_DOCUMENT_MAX_BYTES} bytes",
            field="body",
        )

    return document


def _resolve_roots(
    user_root: Path | None, builtin_root: Path | None
) -> tuple[Path, Path]:
    """Resolve the user and builtin skill roots for a mutation."""
    user = Path(user_root) if user_root is not None else user_skills_dir()
    builtin = Path(builtin_root) if builtin_root is not None else builtin_skills_dir()
    return user, builtin


def _document_body(text: str) -> str:
    """Return the body after the closing front matter fence."""
    lines = text.splitlines()
    end: int | None = None

    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == FRONT_MATTER_FENCE:
            end = index
            break

    if end is None:
        raise SkillError("the front matter is never closed")

    return "\n".join(lines[end + 1 :]).strip()


def _read_existing(skill_file: Path) -> tuple[dict[str, Any], str]:
    """Read the front matter and body of an existing skill file."""
    try:
        text = skill_file.read_text(encoding="utf-8")
    except OSError as err:
        raise SkillStoreError(
            f"Could not read {SKILL_FILENAME}: {err}",
            code="read_failed",
        ) from err

    try:
        front_matter = parse_front_matter(text)
        body = _document_body(text)
    except SkillError as err:
        raise SkillStoreError(
            f"The existing {SKILL_FILENAME} is not valid: {err}",
            code="invalid_existing",
        ) from err

    return front_matter, body


def _unlink_quietly(path: Path) -> None:
    """Remove a temporary file without masking the original failure."""
    try:
        path.unlink()
    except OSError:
        pass


def _atomic_write(user_root: Path, directory: Path, document: str) -> None:
    """Write a skill document through a same-directory temporary file.

    Args:
        user_root: The root the target must stay inside.
        directory: The skill directory.
        document: The complete file content.

    Raises:
        SkillStoreError: If the directory cannot be created, the target
            escapes the root, or the write or replace fails.
    """
    _atomic_write_file(
        user_root,
        directory / SKILL_FILENAME,
        document,
        name=directory.name,
        field="body",
    )


def _atomic_write_file(
    user_root: Path, target: Path, document: str, *, name: str, field: str
) -> None:
    """Write one file of a skill through a temporary file in its directory.

    Args:
        user_root: The root the target must stay inside.
        target: The file to replace.
        document: The complete file content.
        name: The skill name, for the message of a target that escapes the root.
        field: The input field an error is reported for.

    Raises:
        SkillStoreError: If the directory cannot be created, the target
            escapes the root, or the write or replace fails. The previous file
            stays in place, no temporary file is left behind and a directory
            this write created is removed again.
    """
    directory = target.parent
    created_directory = not directory.exists()

    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        raise SkillStoreError(
            f"Could not create the skill directory: {err}",
            code="write_failed",
        ) from err

    if not _inside(user_root, target):
        if created_directory:
            try:
                directory.rmdir()
            except OSError:
                pass
        raise SkillStoreError(
            f"The skill {name} resolves outside {user_root}",
            code="invalid",
            field="name",
        )

    temporary = directory / f".{target.name}.tmp-{uuid4().hex}"

    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(document)
            handle.flush()
            os.fsync(handle.fileno())

        os.chmod(temporary, 0o644)
        os.replace(temporary, target)
    except OSError as err:
        _unlink_quietly(temporary)

        if created_directory:
            try:
                directory.rmdir()
            except OSError:
                pass

        raise SkillStoreError(
            f"Could not write {target.name}: {err}",
            code="write_failed",
            field=field,
        ) from err


def _builtin_skill_file(builtin_root: Path, name: str) -> Path:
    """Return the builtin file for a name, tolerating invalid names."""
    try:
        return skill_dir(builtin_root, name) / SKILL_FILENAME
    except SkillError:
        return builtin_root / name / SKILL_FILENAME


def create_skill(
    name: Any,
    description: Any,
    body: Any,
    *,
    user_root: Path | None = None,
    builtin_root: Path | None = None,
    **unsupported: Any,
) -> SkillMutation:
    """Create one user skill.

    Args:
        name: The skill name.
        description: When the skill should be used.
        body: The instructions shown to the agent.
        user_root: Override the user skills root, for tests.
        builtin_root: Override the builtin skills root, for tests.
        unsupported: Any other keyword argument, which is refused.

    Returns:
        The completed mutation.

    Raises:
        SkillStoreError: If validation fails, an argument is not supported, the
            name is taken in either root, or the file cannot be written.
    """
    reject_unsupported_arguments(unsupported, SKILL_WRITE_ARGUMENTS)
    skill_name = validate_skill_name(name)
    skill_description = validate_skill_description(description)
    skill_body = validate_skill_body(body)
    document = build_skill_document(skill_name, skill_description, skill_body)
    user, builtin = _resolve_roots(user_root, builtin_root)

    try:
        target = skill_dir(user, skill_name)
    except SkillError as err:
        raise SkillStoreError(str(err), field="name") from err

    if target.exists() or _builtin_skill_file(builtin, skill_name).exists():
        raise SkillStoreError(
            f"A skill named {skill_name} already exists", code="conflict"
        )

    _atomic_write(user, target, document)

    return SkillMutation("create", skill_name, target)


def update_skill(
    name: Any,
    *,
    description: Any | None = None,
    body: Any | None = None,
    user_root: Path | None = None,
    builtin_root: Path | None = None,
    **unsupported: Any,
) -> SkillMutation:
    """Update a user skill, preserving fields that are not provided.

    Args:
        name: The skill name.
        description: The replacement description.
        body: The replacement body.
        user_root: Override the user skills root, for tests.
        builtin_root: Override the builtin skills root, for tests.
        unsupported: Any other keyword argument, which is refused.

    Returns:
        The completed mutation.

    Raises:
        SkillStoreError: If validation fails, an argument is not supported, the
            user skill is missing, the name is builtin-only, the existing skill
            declares an optional manifest field this tool cannot preserve, or
            the file cannot be written.
    """
    reject_unsupported_arguments(unsupported, SKILL_WRITE_ARGUMENTS)
    skill_name = validate_skill_name(name)

    if description is None and body is None:
        raise SkillStoreError(
            "description or body is required", code="invalid", field="description"
        )

    skill_description = (
        validate_skill_description(description) if description is not None else None
    )
    skill_body = validate_skill_body(body) if body is not None else None
    user, builtin = _resolve_roots(user_root, builtin_root)

    try:
        target = skill_dir(user, skill_name)
    except SkillError as err:
        raise SkillStoreError(str(err), field="name") from err

    skill_file = target / SKILL_FILENAME

    if not skill_file.is_file():
        if _builtin_skill_file(builtin, skill_name).is_file():
            raise SkillStoreError(
                f"The skill {skill_name} ships with the application and cannot be changed",
                code="builtin_readonly",
                field="name",
            )

        raise SkillStoreError(
            f"No user skill named {skill_name} exists",
            code="not_found",
            field="name",
        )

    front_matter, existing_body = _read_existing(skill_file)
    declared = [
        field_name
        for field_name in (CAPABILITIES_FIELD, PARAMETERS_FIELD, VERSION_FIELD)
        if field_name in front_matter
    ]

    if declared:
        raise SkillStoreError(
            f"The skill {skill_name} declares {', '.join(declared)} in its front "
            "matter and cannot be changed by this tool, which only writes "
            "prompt skills",
            code="extended_manifest",
            field="name",
        )

    resolved_description = (
        skill_description
        if skill_description is not None
        else validate_skill_description(front_matter.get("description"))
    )
    resolved_body = (
        skill_body if skill_body is not None else validate_skill_body(existing_body)
    )
    document = build_skill_document(skill_name, resolved_description, resolved_body)
    _atomic_write(user, target, document)

    return SkillMutation("update", skill_name, target)


def delete_skill(
    name: Any,
    *,
    user_root: Path | None = None,
    builtin_root: Path | None = None,
) -> SkillMutation:
    """Delete one user skill.

    Deleting a name that is absent from the user root succeeds, so a retry is
    safe. A skill that only exists in the builtin root is rejected, and a
    directory with files other than `SKILL.md` is left untouched.

    Args:
        name: The skill name.
        user_root: Override the user skills root, for tests.
        builtin_root: Override the builtin skills root, for tests.

    Returns:
        The completed mutation.

    Raises:
        SkillStoreError: If the name is builtin-only, the directory has extra
            files, or the file cannot be removed.
    """
    skill_name = validate_skill_name(name)
    user, builtin = _resolve_roots(user_root, builtin_root)

    try:
        target = skill_dir(user, skill_name)
    except SkillError as err:
        raise SkillStoreError(str(err), field="name") from err

    skill_file = target / SKILL_FILENAME

    if not skill_file.is_file():
        if _builtin_skill_file(builtin, skill_name).is_file():
            raise SkillStoreError(
                f"The skill {skill_name} ships with the application and cannot be deleted",
                code="builtin_readonly",
                field="name",
            )

        return SkillMutation("delete", skill_name, target)

    try:
        extras = sorted(
            entry.name for entry in target.iterdir() if entry.name != SKILL_FILENAME
        )
    except OSError as err:
        raise SkillStoreError(
            f"Could not inspect the skill directory: {err}",
            code="delete_failed",
        ) from err

    if extras:
        raise SkillStoreError(
            "The skill directory also contains "
            f"{', '.join(extras)}. Remove those files manually before deleting",
            code="extra_files",
        )

    try:
        content = skill_file.read_bytes()
    except OSError as err:
        raise SkillStoreError(
            f"Could not read {SKILL_FILENAME}: {err}",
            code="delete_failed",
        ) from err

    try:
        skill_file.unlink()
    except OSError as err:
        raise SkillStoreError(
            f"Could not delete {SKILL_FILENAME}: {err}",
            code="delete_failed",
        ) from err

    try:
        target.rmdir()
    except OSError as err:
        try:
            skill_file.write_bytes(content)
        except OSError:
            logger.exception("Failed to restore %s after a delete failure", target)

        raise SkillStoreError(
            f"Could not remove the skill directory: {err}",
            code="delete_failed",
        ) from err

    return SkillMutation("delete", skill_name, target)


def validate_registry_document(document: Any) -> str:
    """Validate the server-generated deployment registry of a skill.

    The registry goes through the content validation of a skill body, so it can
    never declare runtime capabilities and can never carry an executable
    script. A deployment never writes the manifest itself.

    Args:
        document: The complete registry content.

    Returns:
        The validated content.

    Raises:
        SkillStoreError: If the content is missing, too large, holds a NUL
            character, opens with a shebang or declares capabilities. The error
            names the registry field.
    """
    try:
        return validate_skill_body(document)
    except SkillStoreError as err:
        raise SkillStoreError(str(err), code=err.code, field="registry") from err


def registry_path(user_root: Path, name: str) -> Path:
    """Return the file that holds the deployment registry of a user skill.

    Args:
        user_root: The user skills root the file has to stay inside.
        name: The validated skill name.

    Returns:
        The path of the registry, whether or not it exists.

    Raises:
        SkillStoreError: If the skill directory or the registry resolves
            outside the user root, including through a symbolic link.
    """
    try:
        path = skill_dir(user_root, name) / DEPLOYMENT_DIRNAME / REGISTRY_FILENAME
    except SkillError as err:
        raise SkillStoreError(str(err), code="invalid", field="name") from err

    if not _inside(user_root, path):
        raise SkillStoreError(
            "The deployment registry of the skill resolves outside the user "
            "skills root",
            code="invalid",
            field="name",
        )

    return path


def write_skill_registry(
    name: Any,
    document: Any,
    *,
    user_root: Path | None = None,
    builtin_root: Path | None = None,
) -> RegistryWrite:
    """Write the deployment registry of a user skill.

    The registry is server-generated content that is written through the same
    path as a skill: the name is validated, the content goes through the
    content validation of the store, and the file is replaced atomically. The
    builtin root is never written.

    Args:
        name: The skill name.
        document: The complete registry content.
        user_root: Override the user skills root, for tests.
        builtin_root: Override the builtin skills root, for tests.

    Returns:
        What was written.

    Raises:
        SkillStoreError: If the name or the content is not valid, the skill
            ships with the application, the user skill is missing, or the file
            cannot be written. The previous registry stays in place, no
            temporary file is left behind and a directory this write created is
            removed again.
    """
    skill_name = validate_skill_name(name)
    content = validate_registry_document(document)
    user, builtin = _resolve_roots(user_root, builtin_root)

    if _inside(builtin, user):
        raise SkillStoreError(
            "The builtin skills root is read-only",
            code="builtin_readonly",
            field="name",
        )

    try:
        target = skill_dir(user, skill_name)
    except SkillError as err:
        raise SkillStoreError(str(err), field="name") from err

    if not (target / SKILL_FILENAME).is_file():
        if _builtin_skill_file(builtin, skill_name).is_file():
            raise SkillStoreError(
                f"The skill {skill_name} ships with the application and cannot be changed",
                code="builtin_readonly",
                field="name",
            )

        raise SkillStoreError(
            f"No user skill named {skill_name} exists",
            code="not_found",
            field="name",
        )

    path = registry_path(user, skill_name)
    _atomic_write_file(user, path, content, name=skill_name, field="registry")

    return RegistryWrite(skill_name, path, len(content.encode("utf-8")))


def read_skill_registry(
    name: Any, *, user_root: Path | None = None
) -> dict[str, Any] | None:
    """Return the deployment registry of a user skill.

    Args:
        name: The skill name.
        user_root: Override the user skills root, for tests.

    Returns:
        The registry, or None when the skill has none.

    Raises:
        SkillStoreError: If the name is not valid, the registry resolves
            outside the user root, or it cannot be read or does not hold a JSON
            object.
    """
    skill_name = validate_skill_name(name)
    user = Path(user_root) if user_root is not None else user_skills_dir()
    path = registry_path(user, skill_name)

    if not path.is_file():
        return None

    try:
        size = path.stat().st_size
    except OSError as err:
        raise SkillStoreError(
            "The deployment registry could not be read", code="read_failed"
        ) from err

    if size > SKILL_BODY_MAX_BYTES:
        raise SkillStoreError(
            f"The deployment registry must be at most {SKILL_BODY_MAX_BYTES} bytes",
            code="too_large",
        )

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as err:
        raise SkillStoreError(
            "The deployment registry could not be read", code="read_failed"
        ) from err
    except UnicodeDecodeError as err:
        raise SkillStoreError(
            "The deployment registry is not valid JSON", code="invalid"
        ) from err

    try:
        document = json.loads(text)
    except (ValueError, RecursionError) as err:
        raise SkillStoreError(
            "The deployment registry is not valid JSON", code="invalid"
        ) from err

    if not isinstance(document, dict):
        raise SkillStoreError(
            "The deployment registry must be a JSON object", code="invalid"
        )

    return document


def log_skill_action(
    action: str,
    *,
    operator: str,
    name: str,
    success: bool,
    body_bytes: int = 0,
    reason: str | None = None,
    phase: str | None = None,
    result: str | None = None,
) -> None:
    """Log a skill mutation without logging the body or description.

    Args:
        action: The attempted action.
        operator: The authenticated user.
        name: The skill name.
        success: Whether the action succeeded.
        body_bytes: Size of the submitted body, when accepted.
        reason: A short failure reason.
        phase: The deployment phase the action belongs to, when it has one.
        result: The result label to log instead of success or failure, for
            example a cancelled deployment.
    """
    outcome = result or ("success" if success else "failure")
    phase_part = f" phase={phase}" if phase else ""

    if success:
        logger.info(
            "Skill action succeeded: operator=%s action=%s name=%s%s result=%s body_bytes=%d",
            operator,
            action,
            name,
            phase_part,
            outcome,
            body_bytes,
        )
    else:
        logger.warning(
            "Skill action failed: operator=%s action=%s name=%s%s result=%s reason=%s",
            operator,
            action,
            name,
            phase_part,
            outcome,
            reason,
        )
