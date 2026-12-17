"""Turn tool-produced images into extra user messages.

An image can only travel in a user message, never in a tool result, and an MCP
harness drops image content in tool results anyway. Tools therefore mark an
image with private keys, and every transport takes them out with the same
helper so the rule is not written twice.
"""

from typing import Any

IMAGE_URL_KEY = "_image_url"
IMAGE_URLS_KEY = "_image_urls"
IMAGE_TEXT_KEY = "_image_text"


def split_tool_image(result: Any) -> tuple[Any, dict[str, Any] | None]:
    """Take images out of a tool result and return one extra user message.

    Supports the original single-image keys (``_image_url`` and
    ``_image_text``) and a multi-image list under ``_image_urls``. Each list
    entry is a mapping with a ``url`` and optional ``text``.

    Args:
        result: What a tool returned. A result that carries no image is returned
            unchanged.

    Returns:
        The result without the image keys, and the extra user message that
        carries the images, or None when the result had no image.
    """
    if not isinstance(result, dict):
        return result, None

    urls = result.pop(IMAGE_URLS_KEY, None)
    single_url = result.pop(IMAGE_URL_KEY, None)
    default_text = result.pop(IMAGE_TEXT_KEY, None) or (
        "Here is the current live image from camera "
        f"'{result.get('camera', 'unknown')}'."
    )

    entries: list[tuple[str | None, str]] = []
    if isinstance(single_url, str) and single_url:
        entries.append((default_text, single_url))
    if isinstance(urls, list):
        for index, item in enumerate(urls):
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            if not isinstance(url, str) or not url:
                continue
            text = item.get("text")
            entries.append((str(text) if text else f"Image {index + 1}.", url))

    if not entries:
        return result, None

    content: list[dict[str, Any]] = []
    for text, url in entries:
        if text:
            content.append({"type": "text", "text": text})
        content.append({"type": "image_url", "image_url": {"url": url}})

    return result, {"role": "user", "content": content}
