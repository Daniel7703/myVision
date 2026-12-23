"""Tool catalog and registry wiring for chat."""

from collections.abc import Callable
from typing import Any, Literal

from myVision.config import FrigateConfig
from myVision.config.classification import SemanticSearchModelEnum
from myVision.genai.prompts import get_attribute_classifications
from myVision.genai.skill_deployment import deployment_enabled
from myVision.genai.skill_tools import process_skill_tool_definitions
from myVision.genai.tool_registry import (
    get_tool_definitions,
    get_write_tool_names,
    register_tool_implementation,
)


def embeddings_language(config: FrigateConfig) -> Literal["english", "multi"]:
    """Return the language capability of the configured embeddings model."""
    # JinaV1 is English-only; every other option handles multiple languages.
    if config.semantic_search.model == SemanticSearchModelEnum.jinav1:
        return "english"

    return "multi"


def tool_definitions_for_config(config: Any) -> list[dict[str, Any]]:
    """Build the tool definitions exposed to the configured chat model."""
    semantic_search_enabled = bool(
        getattr(getattr(config, "semantic_search", None), "enabled", False)
    )
    tools = get_tool_definitions(
        semantic_search_enabled=semantic_search_enabled,
        attribute_classifications=get_attribute_classifications(config),
        embeddings_language=embeddings_language(config),
        skill_deployment_enabled=deployment_enabled(config),
    )

    # A process skill is an ordinary read-only tool next to the chat tools, and
    # only while the executable skill runtime is enabled.
    return tools + process_skill_tool_definitions(config)


def write_tool_names_for_config(config: Any) -> set[str]:
    """Return the names of the write tools this server offers."""
    return get_write_tool_names(tool_definitions_for_config(config))


def register_chat_tool_implementations(
    implementations: dict[str, Callable[..., Any]],
) -> None:
    """Register built-in tool implementations with the shared registry."""
    for name, handler in implementations.items():
        register_tool_implementation(name, handler)
