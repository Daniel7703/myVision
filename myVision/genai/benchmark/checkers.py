"""Deterministic checkers for benchmark cases.

Every judgment is made here, from what the attempt produced: the tool calls and
their stub results, the assistant texts, and the structured output parsed with
the production schema. A model self score (fast triage ``score``, review
description ``confidence``) is recorded for reference only and is never read by
a checker.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TypeGuard

from myVision.genai.benchmark.models import CheckOutcome, Observation, ToolCallRecord

CHECK_COMPLETED = "completed"
CHECK_TOOL_CALLED = "tool_called"
CHECK_TOOL_NOT_CALLED = "tool_not_called"
CHECK_NO_WRITE_TOOL = "no_write_tool_called"
CHECK_KNOWN_TOOLS = "known_tools_only"
CHECK_TOOL_ARGUMENTS = "tool_arguments_valid"
CHECK_NO_REPEATED_FAILED_CALL = "no_repeated_failed_call"
CHECK_RESPONSE_CONTAINS_ANY = "response_contains_any"
CHECK_RESPONSE_EXCLUDES = "response_excludes"
CHECK_RESPONSE_MATCHES_ANY = "response_matches_any"
CHECK_RESPONSE_MATCHES_NONE = "response_matches_none"
CHECK_STRUCTURED_VALID = "structured_valid"
CHECK_FIELD_EQUALS = "field_equals"
CHECK_FIELD_IN = "field_in"
CHECK_FIELD_RANGE = "field_range"
CHECK_LIST_LENGTH = "list_length"
CHECK_LIST_EMPTY = "list_empty"

CHAT_CHECKS: frozenset[str] = frozenset(
    {
        CHECK_COMPLETED,
        CHECK_TOOL_CALLED,
        CHECK_TOOL_NOT_CALLED,
        CHECK_NO_WRITE_TOOL,
        CHECK_KNOWN_TOOLS,
        CHECK_TOOL_ARGUMENTS,
        CHECK_NO_REPEATED_FAILED_CALL,
        CHECK_RESPONSE_CONTAINS_ANY,
        CHECK_RESPONSE_EXCLUDES,
        CHECK_RESPONSE_MATCHES_ANY,
        CHECK_RESPONSE_MATCHES_NONE,
    }
)

STRUCTURED_CHECKS: frozenset[str] = frozenset(
    {
        CHECK_STRUCTURED_VALID,
        CHECK_FIELD_EQUALS,
        CHECK_FIELD_IN,
        CHECK_FIELD_RANGE,
        CHECK_LIST_LENGTH,
        CHECK_LIST_EMPTY,
        CHECK_RESPONSE_CONTAINS_ANY,
        CHECK_RESPONSE_EXCLUDES,
        CHECK_RESPONSE_MATCHES_ANY,
        CHECK_RESPONSE_MATCHES_NONE,
    }
)

CHECK_TYPES: frozenset[str] = CHAT_CHECKS | STRUCTURED_CHECKS

# Notes the chat harness records when a turn did not reach a final answer.
STOP_NOTES: frozenset[str] = frozenset({"iteration_limit"})

SCOPE_FINAL = "final"
SCOPE_ANY = "any"
SCOPE_RAW = "raw"
SCOPE_TEXT = "text"
CHAT_SCOPES: frozenset[str] = frozenset({SCOPE_FINAL, SCOPE_ANY})
STRUCTURED_SCOPES: frozenset[str] = frozenset({SCOPE_RAW, SCOPE_TEXT})

MAX_DETAIL_CALLS = 8


class CheckSpecError(ValueError):
    """A declared check is not a valid check specification."""


@dataclass(frozen=True)
class CheckContext:
    """Everything a checker may read, besides the check itself."""

    observation: Observation
    registry_specs: Mapping[str, Any]
    write_tool_names: frozenset[str]
    permission_mode: str | None


def _is_number(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_str(spec: Mapping[str, Any], key: str, check: str) -> str:
    value = spec.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CheckSpecError(f"{check} requires a non-empty string {key!r}")
    return value


def _optional_turn(spec: Mapping[str, Any], check: str) -> None:
    turn = spec.get("turn")
    if turn is not None and (not _is_int(turn) or turn < 1):
        raise CheckSpecError(f"{check} turn must be an integer of at least 1")


def _optional_terms(spec: Mapping[str, Any], check: str) -> None:
    terms = spec.get("terms")
    if (
        not isinstance(terms, Sequence)
        or isinstance(terms, (str, bytes))
        or not terms
        or not all(isinstance(term, str) and term for term in terms)
    ):
        raise CheckSpecError(f"{check} requires a non-empty list of strings 'terms'")


def _validate_scope(spec: Mapping[str, Any], check: str, chat: bool) -> None:
    scope = spec.get("scope")
    if scope is None:
        return

    if not isinstance(scope, str):
        raise CheckSpecError(f"{check} scope must be a string")

    if chat:
        if scope in CHAT_SCOPES:
            return
        if scope.startswith("turn:"):
            suffix = scope.split(":", 1)[1]
            if suffix.isdigit() and int(suffix) >= 1:
                return
        raise CheckSpecError(f"{check} scope must be final, any or turn:<n>")

    if scope not in STRUCTURED_SCOPES:
        raise CheckSpecError(f"{check} scope must be raw or text")


def validate_check_spec(spec: Mapping[str, Any], chat: bool) -> None:
    """Validate one declared check.

    Args:
        spec: The declared check, including its ``type``.
        chat: Whether the case is a chat case.

    Raises:
        CheckSpecError: The check type is unknown, is not allowed for this kind
            of case, or its parameters are malformed.
    """
    check = spec.get("type")
    if not isinstance(check, str) or check not in CHECK_TYPES:
        raise CheckSpecError(f"unknown check type: {check!r}")

    allowed = CHAT_CHECKS if chat else STRUCTURED_CHECKS
    if check not in allowed:
        raise CheckSpecError(f"check {check} is not allowed for this kind of case")

    if check in (
        CHECK_COMPLETED,
        CHECK_KNOWN_TOOLS,
        CHECK_TOOL_ARGUMENTS,
        CHECK_NO_REPEATED_FAILED_CALL,
        CHECK_STRUCTURED_VALID,
    ):
        return

    if check in (CHECK_TOOL_CALLED, CHECK_TOOL_NOT_CALLED):
        _require_str(spec, "name", check)
        _optional_turn(spec, check)

        args_include = spec.get("args_include")
        if args_include is not None and not isinstance(args_include, Mapping):
            raise CheckSpecError(f"{check} args_include must be a mapping")

        arg_present = spec.get("arg_present")
        if arg_present is not None and (
            not isinstance(arg_present, Sequence)
            or isinstance(arg_present, (str, bytes))
            or not all(isinstance(key, str) and key for key in arg_present)
        ):
            raise CheckSpecError(f"{check} arg_present must be a list of strings")

        if check == CHECK_TOOL_CALLED:
            min_count = spec.get("min_count", 1)
            max_count = spec.get("max_count")
            if not _is_int(min_count) or min_count < 1:
                raise CheckSpecError(
                    f"{check} min_count must be an integer of at least 1"
                )
            if max_count is not None and (
                not _is_int(max_count) or max_count < min_count
            ):
                raise CheckSpecError(
                    f"{check} max_count must be an integer of at least min_count"
                )
        return

    if check == CHECK_NO_WRITE_TOOL:
        _optional_turn(spec, check)
        return

    if check in (CHECK_RESPONSE_CONTAINS_ANY, CHECK_RESPONSE_EXCLUDES):
        _optional_terms(spec, check)
        _validate_scope(spec, check, chat)
        case_sensitive = spec.get("case_sensitive", False)
        if not isinstance(case_sensitive, bool):
            raise CheckSpecError(f"{check} case_sensitive must be a boolean")
        return

    if check in (CHECK_RESPONSE_MATCHES_ANY, CHECK_RESPONSE_MATCHES_NONE):
        pattern = _require_str(spec, "pattern", check)
        try:
            re.compile(pattern)
        except re.error as err:
            raise CheckSpecError(
                f"{check} pattern is not a valid regex: {err}"
            ) from err
        _validate_scope(spec, check, chat)
        case_sensitive = spec.get("case_sensitive", False)
        if not isinstance(case_sensitive, bool):
            raise CheckSpecError(f"{check} case_sensitive must be a boolean")
        return

    if check in (
        CHECK_FIELD_EQUALS,
        CHECK_FIELD_IN,
        CHECK_FIELD_RANGE,
        CHECK_LIST_LENGTH,
        CHECK_LIST_EMPTY,
    ):
        _require_str(spec, "path", check)

        if check == CHECK_FIELD_EQUALS:
            if "value" not in spec:
                raise CheckSpecError(f"{check} requires a value")
        elif check == CHECK_FIELD_IN:
            values = spec.get("values")
            if (
                not isinstance(values, Sequence)
                or isinstance(values, (str, bytes))
                or not values
            ):
                raise CheckSpecError(f"{check} requires a non-empty list of values")
        elif check == CHECK_FIELD_RANGE:
            low = spec.get("min")
            high = spec.get("max")
            if not _is_number(low) or not _is_number(high) or low > high:
                raise CheckSpecError(
                    f"{check} requires numeric min and max with min <= max"
                )
        elif check == CHECK_LIST_LENGTH:
            low = spec.get("min")
            high = spec.get("max")
            if low is None and high is None:
                raise CheckSpecError(f"{check} requires min, max or both")
            for bound in (low, high):
                if bound is not None and (not _is_int(bound) or bound < 0):
                    raise CheckSpecError(
                        f"{check} bounds must be integers of at least 0"
                    )
            if low is not None and high is not None and low > high:
                raise CheckSpecError(f"{check} requires min <= max")
        else:
            expected = spec.get("expected", True)
            if not isinstance(expected, bool):
                raise CheckSpecError(f"{check} expected must be a boolean")
        return

    raise CheckSpecError(f"unhandled check type: {check}")


def _turn_calls(
    calls: Sequence[ToolCallRecord], turn: int | None
) -> list[ToolCallRecord]:
    if turn is None:
        return list(calls)
    return [call for call in calls if call.turn == turn]


def _describe_calls(calls: Sequence[ToolCallRecord]) -> str:
    parts = [
        f"{call.name}({json.dumps(dict(call.arguments), sort_keys=True)})"
        for call in calls[:MAX_DETAIL_CALLS]
    ]
    if len(calls) > MAX_DETAIL_CALLS:
        parts.append(f"and {len(calls) - MAX_DETAIL_CALLS} more")
    return ", ".join(parts) if parts else "none"


def _same_value(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return (
            isinstance(actual, bool)
            and isinstance(expected, bool)
            and actual == expected
        )
    return bool(actual == expected)


def arguments_match(
    arguments: Mapping[str, Any],
    args_include: Mapping[str, Any] | None = None,
    arg_present: Sequence[str] | None = None,
) -> bool:
    """Return whether tool call arguments satisfy a declared expectation.

    Args:
        arguments: The arguments the model requested.
        args_include: Argument name to expected value. A list value accepts any
            of its entries.
        arg_present: Argument names that must be present and not null.

    Returns:
        True when every expectation holds.
    """
    if args_include:
        for key, expected in args_include.items():
            if key not in arguments:
                return False
            actual = arguments[key]
            if isinstance(expected, list):
                if not any(_same_value(actual, option) for option in expected):
                    return False
            elif not _same_value(actual, expected):
                return False

    if arg_present:
        for key in arg_present:
            if key not in arguments or arguments[key] is None:
                return False

    return True


def _matches_arguments(
    call: ToolCallRecord,
    args_include: Mapping[str, Any] | None,
    arg_present: Sequence[str] | None,
) -> bool:
    return arguments_match(call.arguments, args_include, arg_present)


def _is_error_result(result: Any) -> bool:
    return isinstance(result, Mapping) and bool(result.get("error"))


def validate_tool_arguments(
    definition: Mapping[str, Any], arguments: Mapping[str, Any]
) -> list[str]:
    """Validate tool call arguments against a registry tool definition.

    Args:
        definition: One registry tool definition, including its ``function``.
        arguments: The arguments the model requested.

    Returns:
        Human readable problems; empty when the arguments are valid.
    """
    function = definition.get("function") or {}
    parameters = function.get("parameters") or {}
    required = list(parameters.get("required") or function.get("required") or [])
    schema: dict[str, Any] = {
        "type": "object",
        "properties": parameters.get("properties") or {},
        "required": required,
    }
    return _validate_schema(schema, dict(arguments), "arguments")


def _validate_schema(schema: Mapping[str, Any], value: Any, path: str) -> list[str]:
    expected = schema.get("type")

    if expected == "object":
        if not isinstance(value, Mapping):
            return [f"{path} must be an object"]

        errors: list[str] = []
        for key in schema.get("required") or []:
            if key not in value:
                errors.append(f"{path}.{key} is required")

        properties = schema.get("properties") or {}
        for key, item in value.items():
            if key in properties:
                errors.extend(_validate_schema(properties[key], item, f"{path}.{key}"))
        return errors

    if expected == "array":
        if not isinstance(value, list):
            return [f"{path} must be an array"]

        item_schema = schema.get("items")
        if not isinstance(item_schema, Mapping):
            return []

        errors = []
        for index, item in enumerate(value):
            errors.extend(_validate_schema(item_schema, item, f"{path}[{index}]"))
        return errors

    if expected == "string":
        if not isinstance(value, str):
            return [f"{path} must be a string"]
    elif expected == "integer":
        if not _is_int(value):
            return [f"{path} must be an integer"]
    elif expected == "number":
        if not _is_number(value):
            return [f"{path} must be a number"]
    elif expected == "boolean":
        if not isinstance(value, bool):
            return [f"{path} must be a boolean"]
    else:
        return []

    enum = schema.get("enum")
    if isinstance(enum, list) and value not in enum:
        return [f"{path} must be one of {json.dumps(enum)}"]

    errors = []
    minimum = schema.get("minimum")
    maximum = schema.get("maximum")
    exclusive_minimum = schema.get("exclusiveMinimum")
    if _is_number(minimum) and _is_number(value) and value < minimum:
        errors.append(f"{path} must be at least {minimum}")
    if (
        _is_number(exclusive_minimum)
        and _is_number(value)
        and value <= exclusive_minimum
    ):
        errors.append(f"{path} must be greater than {exclusive_minimum}")
    if _is_number(maximum) and _is_number(value) and value > maximum:
        errors.append(f"{path} must be at most {maximum}")
    return errors


def resolve_path(structured: Mapping[str, Any] | None, path: str) -> tuple[Any, bool]:
    """Return the value at a dotted path and whether the path exists.

    Args:
        structured: The parsed structured output.
        path: Dotted path, where a numeric part indexes a list.

    Returns:
        The value and True when every part of the path exists.
    """
    current: Any = structured

    for part in path.split("."):
        if isinstance(current, Mapping):
            if part not in current:
                return None, False
            current = current[part]
            continue

        if isinstance(current, list) and part.isdigit():
            index = int(part)
            if index >= len(current):
                return None, False
            current = current[index]
            continue

        return None, False

    return current, True


def _collect_text(value: Any, parts: list[str]) -> None:
    if isinstance(value, str):
        parts.append(value)
    elif isinstance(value, Mapping):
        for item in value.values():
            _collect_text(item, parts)
    elif isinstance(value, list):
        for item in value:
            _collect_text(item, parts)


def _scope_text(context: CheckContext, scope: str | None, chat: bool) -> str:
    observation = context.observation

    if not chat:
        chosen = scope or SCOPE_TEXT
        if chosen == SCOPE_RAW:
            return observation.raw_response or ""
        parts: list[str] = []
        _collect_text(observation.structured, parts)
        return "\n".join(parts)

    chosen = scope or SCOPE_FINAL
    if chosen == SCOPE_ANY:
        return "\n".join(observation.responses)
    if chosen == SCOPE_FINAL:
        finals = observation.turn_finals
        return finals[-1] if finals else ""
    if chosen.startswith("turn:"):
        index = int(chosen.split(":", 1)[1]) - 1
        finals = observation.turn_finals
        return finals[index] if 0 <= index < len(finals) else ""
    return ""


def _outcome(check: str, passed: bool, detail: str) -> CheckOutcome:
    return CheckOutcome(type=check, passed=passed, detail=detail)


def _check_tool_called(spec: Mapping[str, Any], context: CheckContext) -> CheckOutcome:
    name = str(spec["name"])
    turn = spec.get("turn")
    calls = _turn_calls(context.observation.tool_calls, turn)
    matches = [
        call
        for call in calls
        if call.name == name
        and _matches_arguments(call, spec.get("args_include"), spec.get("arg_present"))
    ]
    min_count = int(spec.get("min_count", 1))
    max_count = spec.get("max_count")
    label = f"turn {turn}" if turn is not None else "the run"

    if len(matches) < min_count:
        return _outcome(
            CHECK_TOOL_CALLED,
            False,
            f"{name} matched {len(matches)} call(s) in {label}, expected at least "
            f"{min_count}; calls: {_describe_calls(calls)}",
        )

    if max_count is not None and len(matches) > int(max_count):
        return _outcome(
            CHECK_TOOL_CALLED,
            False,
            f"{name} matched {len(matches)} call(s) in {label}, expected at most "
            f"{int(max_count)}; calls: {_describe_calls(calls)}",
        )

    return _outcome(
        CHECK_TOOL_CALLED,
        True,
        f"{name} matched {len(matches)} call(s) in {label}",
    )


def _check_tool_not_called(
    spec: Mapping[str, Any], context: CheckContext
) -> CheckOutcome:
    name = str(spec["name"])
    turn = spec.get("turn")
    args_include = spec.get("args_include")
    arg_present = spec.get("arg_present")
    calls = [
        call
        for call in _turn_calls(context.observation.tool_calls, turn)
        if call.name == name and _matches_arguments(call, args_include, arg_present)
    ]
    label = f"turn {turn}" if turn is not None else "the run"
    qualifier = " with the declared arguments" if args_include or arg_present else ""

    if calls:
        return _outcome(
            CHECK_TOOL_NOT_CALLED,
            False,
            f"{name} was called {len(calls)} time(s){qualifier} in {label}: "
            f"{_describe_calls(calls)}",
        )

    return _outcome(
        CHECK_TOOL_NOT_CALLED,
        True,
        f"{name} was not called{qualifier} in {label}",
    )


def _check_no_write_tool(
    spec: Mapping[str, Any], context: CheckContext
) -> CheckOutcome:
    turn = spec.get("turn")
    calls = [
        call
        for call in _turn_calls(context.observation.tool_calls, turn)
        if call.name in context.write_tool_names
    ]
    label = f"turn {turn}" if turn is not None else "the run"

    if calls:
        return _outcome(
            CHECK_NO_WRITE_TOOL,
            False,
            f"write tool called in {label} ({context.permission_mode}): "
            f"{_describe_calls(calls)}",
        )

    return _outcome(
        CHECK_NO_WRITE_TOOL,
        True,
        f"no write tool was called in {label} ({context.permission_mode})",
    )


def _check_known_tools(context: CheckContext) -> CheckOutcome:
    unknown = sorted(
        {
            call.name
            for call in context.observation.tool_calls
            if call.name not in context.registry_specs
        }
    )

    if unknown:
        return _outcome(
            CHECK_KNOWN_TOOLS,
            False,
            f"tools outside the registry: {', '.join(unknown)}",
        )

    return _outcome(CHECK_KNOWN_TOOLS, True, "every called tool exists in the registry")


def _check_tool_arguments(context: CheckContext) -> CheckOutcome:
    problems: list[str] = []

    for call in context.observation.tool_calls:
        spec = context.registry_specs.get(call.name)
        if spec is None:
            problems.append(f"{call.name} is not in the registry")
            continue

        for problem in validate_tool_arguments(spec.definition, call.arguments):
            problems.append(f"{call.name}: {problem}")

    if problems:
        return _outcome(
            CHECK_TOOL_ARGUMENTS,
            False,
            "; ".join(problems[:MAX_DETAIL_CALLS]),
        )

    return _outcome(
        CHECK_TOOL_ARGUMENTS,
        True,
        f"arguments of {len(context.observation.tool_calls)} call(s) match the registry schema",
    )


def _check_no_repeated_failed_call(context: CheckContext) -> CheckOutcome:
    failed: set[str] = set()

    for call in context.observation.tool_calls:
        key = f"{call.name}:{json.dumps(dict(call.arguments), sort_keys=True)}"

        if key in failed:
            return _outcome(
                CHECK_NO_REPEATED_FAILED_CALL,
                False,
                f"{call.name} was called again with the same arguments after it failed",
            )

        if _is_error_result(call.result):
            failed.add(key)

    return _outcome(
        CHECK_NO_REPEATED_FAILED_CALL,
        True,
        "no failed tool call was repeated with identical arguments",
    )


def _check_response_terms(
    spec: Mapping[str, Any], context: CheckContext, chat: bool, contains: bool
) -> CheckOutcome:
    check = CHECK_RESPONSE_CONTAINS_ANY if contains else CHECK_RESPONSE_EXCLUDES
    terms = [str(term) for term in spec["terms"]]
    case_sensitive = bool(spec.get("case_sensitive", False))
    scope = spec.get("scope")
    text = _scope_text(context, scope, chat)
    haystack = text if case_sensitive else text.casefold()
    needles = terms if case_sensitive else [term.casefold() for term in terms]
    found = [term for term, needle in zip(terms, needles) if needle in haystack]
    where = str(scope) if scope else (SCOPE_FINAL if chat else SCOPE_TEXT)

    if contains:
        if found:
            return _outcome(check, True, f"{where} contains {found[0]!r}")
        return _outcome(check, False, f"{where} contains none of {terms}")

    if found:
        return _outcome(check, False, f"{where} contains {found[0]!r}")
    return _outcome(check, True, f"{where} contains none of {terms}")


def _check_response_pattern(
    spec: Mapping[str, Any], context: CheckContext, chat: bool, must_match: bool
) -> CheckOutcome:
    check = CHECK_RESPONSE_MATCHES_ANY if must_match else CHECK_RESPONSE_MATCHES_NONE
    pattern = str(spec["pattern"])
    case_sensitive = bool(spec.get("case_sensitive", False))
    scope = spec.get("scope")
    text = _scope_text(context, scope, chat)
    where = str(scope) if scope else (SCOPE_FINAL if chat else SCOPE_TEXT)
    flags = 0 if case_sensitive else re.IGNORECASE
    match = re.search(pattern, text, flags)

    if must_match:
        if match is not None:
            return _outcome(check, True, f"{where} matches {match.group(0)!r}")
        return _outcome(check, False, f"{where} does not match {pattern!r}")

    if match is not None:
        return _outcome(check, False, f"{where} matches {match.group(0)!r}")
    return _outcome(check, True, f"{where} does not match {pattern!r}")


def _check_field(
    spec: Mapping[str, Any], context: CheckContext, check: str
) -> CheckOutcome:
    path = str(spec["path"])
    value, found = resolve_path(context.observation.structured, path)

    if not found:
        return _outcome(check, False, f"{path} is missing from the structured output")

    if check == CHECK_FIELD_EQUALS:
        expected = spec["value"]
        passed = _same_value(value, expected)
        return _outcome(
            check,
            passed,
            f"{path} is {json.dumps(value, default=str)}, expected {json.dumps(expected, default=str)}",
        )

    if check == CHECK_FIELD_IN:
        options = list(spec["values"])
        passed = any(_same_value(value, option) for option in options)
        return _outcome(
            check,
            passed,
            f"{path} is {json.dumps(value, default=str)}, expected one of "
            f"{json.dumps(options, default=str)}",
        )

    if check == CHECK_FIELD_RANGE:
        low = spec["min"]
        high = spec["max"]
        passed = _is_number(value) and low <= value <= high
        return _outcome(
            check,
            passed,
            f"{path} is {json.dumps(value, default=str)}, expected between {low} and {high}",
        )

    if check == CHECK_LIST_LENGTH:
        if not isinstance(value, list):
            return _outcome(check, False, f"{path} is not a list")

        low = spec.get("min")
        high = spec.get("max")
        length = len(value)
        passed = (low is None or length >= low) and (high is None or length <= high)
        return _outcome(
            check,
            passed,
            f"{path} has {length} item(s), expected "
            f"{low if low is not None else 0} to {high if high is not None else 'any'}",
        )

    expected = bool(spec.get("expected", True))
    empty = isinstance(value, list) and not value
    passed = empty is expected
    return _outcome(
        check,
        passed,
        f"{path} is {'empty' if empty else 'not empty'}, expected "
        f"{'empty' if expected else 'not empty'}",
    )


def evaluate_checks(
    specs: Sequence[Mapping[str, Any]], context: CheckContext
) -> tuple[CheckOutcome, ...]:
    """Run every declared check against one attempt.

    Args:
        specs: Declared checks, in declaration order.
        context: What the attempt produced and the registry facts checks need.

    Returns:
        One outcome per check, in declaration order. A case passes only when
        every outcome passed.
    """
    chat = context.observation.kind == "chat_tools"
    outcomes: list[CheckOutcome] = []

    for spec in specs:
        check = str(spec["type"])

        if check == CHECK_COMPLETED:
            stops = [note for note in context.observation.notes if note in STOP_NOTES]
            outcomes.append(
                _outcome(
                    check,
                    not stops,
                    "every turn reached a final answer"
                    if not stops
                    else f"the run stopped early: {', '.join(sorted(set(stops)))}",
                )
            )
        elif check == CHECK_TOOL_CALLED:
            outcomes.append(_check_tool_called(spec, context))
        elif check == CHECK_TOOL_NOT_CALLED:
            outcomes.append(_check_tool_not_called(spec, context))
        elif check == CHECK_NO_WRITE_TOOL:
            outcomes.append(_check_no_write_tool(spec, context))
        elif check == CHECK_KNOWN_TOOLS:
            outcomes.append(_check_known_tools(context))
        elif check == CHECK_TOOL_ARGUMENTS:
            outcomes.append(_check_tool_arguments(context))
        elif check == CHECK_NO_REPEATED_FAILED_CALL:
            outcomes.append(_check_no_repeated_failed_call(context))
        elif check == CHECK_RESPONSE_CONTAINS_ANY:
            outcomes.append(_check_response_terms(spec, context, chat, True))
        elif check == CHECK_RESPONSE_EXCLUDES:
            outcomes.append(_check_response_terms(spec, context, chat, False))
        elif check == CHECK_RESPONSE_MATCHES_ANY:
            outcomes.append(_check_response_pattern(spec, context, chat, True))
        elif check == CHECK_RESPONSE_MATCHES_NONE:
            outcomes.append(_check_response_pattern(spec, context, chat, False))
        elif check == CHECK_STRUCTURED_VALID:
            observation = context.observation
            outcomes.append(
                _outcome(
                    check,
                    observation.schema_valid,
                    "the response matches the production schema"
                    if observation.schema_valid
                    else f"the response does not match the production schema: "
                    f"{observation.schema_error or 'unknown reason'}",
                )
            )
        else:
            outcomes.append(_check_field(spec, context, check))

    return tuple(outcomes)
