"""Configuration for how detection models start when Frigate starts."""

from enum import Enum
from typing import Annotated, Any

from pydantic import BeforeValidator


class ModelAutoStartEnum(str, Enum):
    """Whether configured detection models start on their own.

    restore: start every model an administrator did not stop
    never: start every model stopped until an administrator starts it
    """

    restore = "restore"
    never = "never"


def _validate_policy(value: Any) -> Any:
    """Reject a policy that is not defined.

    Args:
        value: The raw policy value from the config.

    Returns:
        The value unchanged, so that Pydantic applies its own enum parsing.

    Raises:
        ValueError: If the value is not a defined policy.
    """
    if isinstance(value, ModelAutoStartEnum):
        return value

    if isinstance(value, str) and value in {
        policy.value for policy in ModelAutoStartEnum
    }:
        return value

    allowed = ", ".join(policy.value for policy in ModelAutoStartEnum)
    raise ValueError(f"model_auto_start must be one of: {allowed}")


# the enum with a rejection message that names the field and every valid policy
ModelAutoStart = Annotated[ModelAutoStartEnum, BeforeValidator(_validate_policy)]
