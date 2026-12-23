"""OpenAI Provider for Frigate AI."""

import base64
import json
import logging
import time
from collections.abc import AsyncGenerator
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

import httpx
from httpx import TimeoutException
from openai import AsyncOpenAI, OpenAI

from myVision.config import GenAIProviderEnum, GenAITranscriptionProtocolEnum
from myVision.genai import GenAIClient, register_genai_provider
from myVision.genai.utils import interleave_images

logger = logging.getLogger(__name__)


# gpt-transcribe replaced the singular `language` field with a `languages` array
# and rejects a request that sends both. Older transcription models
# (gpt-4o-transcribe, gpt-4o-mini-transcribe, whisper-1) still take the singular
# form. https://developers.openai.com/api/docs/guides/speech-to-text
_LANGUAGES_ARRAY_MODEL_PREFIX = "gpt-transcribe"

# Alibaba Cloud Token Plan gateways expose the Qwen audio models through the
# DashScope multimodal generation API instead of the OpenAI transcription route.
_TOKEN_PLAN_ASR_PATH = "/api/v1/services/aigc/multimodal-generation/generation"

# Keep transcription failures bounded: retries apply only to transient errors.
_TRANSCRIPTION_MAX_ATTEMPTS = 3
_TRANSCRIPTION_RETRY_BACKOFF_SECONDS = 0.25

_AUDIO_FORMAT_ALIASES = {
    "wav": "wav",
    "wave": "wav",
    "vnd.wave": "wav",
    "x-wav": "wav",
    "mpeg": "mp3",
    "mp3": "mp3",
    "ogg": "ogg",
    "opus": "opus",
    "flac": "flac",
    "aac": "aac",
    "m4a": "m4a",
    "mp4": "mp4",
    "webm": "webm",
}


def _token_plan_asr_endpoint(base_url: str | None) -> str | None:
    """Return the DashScope ASR endpoint for a Token Plan base URL, if applicable."""
    if not base_url:
        return None

    parts = urlsplit(base_url)
    host = (parts.hostname or "").lower()
    if not (
        host.startswith("token-plan.")
        and host.endswith(".maas.aliyuncs.com")
        and "/compatible-mode/" in parts.path
    ):
        return None

    return urlunsplit((parts.scheme, parts.netloc, _TOKEN_PLAN_ASR_PATH, "", ""))


def _dashscope_endpoint_from_base_url(base_url: str | None) -> str | None:
    """Derive the DashScope multimodal endpoint from a provider base URL."""
    if not base_url:
        return None
    parts = urlsplit(base_url)
    if not parts.scheme or not parts.netloc:
        return None
    return urlunsplit((parts.scheme, parts.netloc, _TOKEN_PLAN_ASR_PATH, "", ""))


def _safe_endpoint_for_log(endpoint: str | None) -> str:
    """Strip credentials and query strings before logging an endpoint."""
    if not endpoint:
        return "sdk"
    parts = urlsplit(endpoint)
    host = parts.hostname or ""
    try:
        if parts.port is not None:
            host = f"{host}:{parts.port}"
    except ValueError:
        pass
    return urlunsplit((parts.scheme, host, parts.path, "", "")) or "<invalid>"


def _sanitize_transcription_detail(value: Any, api_key: str | None) -> str:
    """Return a short, safe error detail for logs."""
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    if api_key:
        value = value.replace(str(api_key), "[redacted]")
    value = " ".join(value.split())
    return cast(str, value[:200])


def _extract_response_error_detail(response: Any, api_key: str | None) -> str:
    """Extract a short error message from an HTTP response without headers."""
    payload: Any = None
    try:
        payload = response.json()
    except Exception:
        payload = None

    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("code")
            if message:
                return _sanitize_transcription_detail(message, api_key)
        message = payload.get("message") or payload.get("error") or payload.get("code")
        if message:
            return _sanitize_transcription_detail(message, api_key)

    text = getattr(response, "text", None)
    if isinstance(text, str) and text.strip():
        return _sanitize_transcription_detail(text, api_key)
    return ""


def _classify_transcription_status(status_code: int | None) -> str:
    """Map an HTTP status code to a stable error category."""
    if status_code in (401, 403):
        return "authentication"
    if status_code == 404:
        return "endpoint_not_found"
    if status_code == 429:
        return "rate_limited"
    if status_code == 408:
        return "timeout"
    if status_code in (400, 422):
        return "invalid_request"
    if status_code is not None and 500 <= status_code <= 599:
        return "server_error"
    return "http_error"


def _classify_transcription_exception(
    exc: Exception, api_key: str | None
) -> tuple[int | None, str, str]:
    """Return (status_code, category, safe detail) for a transcription failure."""
    status_code = getattr(exc, "status_code", None)
    if not isinstance(status_code, int):
        response = getattr(exc, "response", None)
        status_code = getattr(response, "status_code", None)
        if not isinstance(status_code, int):
            status_code = None

    if status_code is not None:
        response = getattr(exc, "response", None)
        detail = (
            _extract_response_error_detail(response, api_key)
            if response is not None
            else ""
        )
        body = getattr(exc, "body", None)
        if not detail and body is not None:
            detail = _sanitize_transcription_detail(body, api_key)
        if not detail:
            detail = _sanitize_transcription_detail(str(exc), api_key)
        return status_code, _classify_transcription_status(status_code), detail

    name = type(exc).__name__.lower()
    if isinstance(exc, TimeoutException) or "timeout" in name:
        return None, "timeout", ""
    if (
        "connection" in name
        or "network" in name
        or isinstance(exc, httpx.TransportError)
    ):
        return None, "network_error", ""
    return None, "unknown", _sanitize_transcription_detail(str(exc), api_key)


def _is_retryable_transcription_error(status_code: int | None, category: str) -> bool:
    if category in ("timeout", "network_error", "rate_limited", "server_error"):
        return True
    return status_code in (408, 429) or (
        status_code is not None and 500 <= status_code <= 599
    )


def _audio_format_from_mime_type(mime_type: str | None) -> str:
    """Map a MIME type to the format name expected by DashScope ASR."""
    mime = (mime_type or "audio/wav").split(";", 1)[0].strip().lower()
    if "/" not in mime:
        return _AUDIO_FORMAT_ALIASES.get(mime, "wav")

    subtype = mime.split("/", 1)[1]
    return _AUDIO_FORMAT_ALIASES.get(subtype, subtype or "wav")


def _dashscope_transcription_text(payload: Any) -> str | None:
    """Extract transcript text from a DashScope multimodal response."""
    if not isinstance(payload, dict):
        return None

    output = payload.get("output")
    if isinstance(output, dict):
        text = output.get("text")
        if isinstance(text, str) and text.strip():
            return text.strip()
        sentence = output.get("sentence")
        if isinstance(sentence, dict):
            text = sentence.get("text")
            if isinstance(text, str) and text.strip():
                return text.strip()

    text = payload.get("text")
    return text.strip() if isinstance(text, str) and text.strip() else None


def _stats_from_openai_usage(usage: Any) -> dict[str, Any] | None:
    """Build a stats dict from an OpenAI-compatible usage object."""
    if usage is None:
        return None
    prompt_tokens = getattr(usage, "prompt_tokens", None)
    completion_tokens = getattr(usage, "completion_tokens", None)
    if prompt_tokens is None and completion_tokens is None:
        return None
    stats: dict[str, Any] = {}
    if isinstance(prompt_tokens, int):
        stats["prompt_tokens"] = prompt_tokens
    if isinstance(completion_tokens, int):
        stats["completion_tokens"] = completion_tokens
    return stats or None


def _context_size_from_model(model: Any) -> int | None:
    """Read the context window from an OpenAI-compatible /models entry.

    vLLM reports ``max_model_len``. OpenRouter reports ``context_length`` as the
    largest window any of its providers offers, and ``top_provider.context_length``
    for the provider it routes to first. The latter can be smaller, so it is
    preferred to avoid sending more than the serving provider accepts.
    """
    top_provider = getattr(model, "top_provider", None)
    candidates = (
        getattr(model, "max_model_len", None),
        top_provider.get("context_length") if isinstance(top_provider, dict) else None,
        getattr(model, "context_length", None),
    )

    for value in candidates:
        if isinstance(value, int) and value > 0:
            return value

    return None


@register_genai_provider(GenAIProviderEnum.openai)
class OpenAIClient(GenAIClient):
    """Generative AI client for Frigate using OpenAI."""

    provider: OpenAI
    context_size: int | None = None

    def _client_options(self) -> dict[str, Any]:
        """Build the constructor options shared by the sync and async clients.

        Subclasses (e.g. Azure) should raise on configuration errors; the
        manager catches construction failures and disables the provider.
        """
        # Extract context_size from provider_options as it's not a valid OpenAI client parameter
        # It will be used in get_context_size() instead
        provider_opts = {
            k: v
            for k, v in self.genai_config.provider_options.items()
            if k != "context_size"
        }

        if self.genai_config.base_url:
            provider_opts["base_url"] = self.genai_config.base_url

        return {"api_key": self.genai_config.api_key, **provider_opts}

    def _init_provider(self) -> OpenAI:
        """Initialize the client."""
        return OpenAI(**self._client_options())

    def _init_async_provider(self) -> AsyncOpenAI:
        """Create an async client for streaming chat.

        A new client is created per stream because its connection pool binds
        to the event loop that first uses it.
        """
        return AsyncOpenAI(**self._client_options())

    def _send(
        self,
        prompt: str,
        images: list[bytes],
        response_format: dict | None = None,
        enable_thinking: bool | None = None,
        image_captions: list[str] | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
    ) -> str | None:
        """Submit a request to OpenAI."""
        messages_content: list[dict] = []
        for part in interleave_images(prompt, images, image_captions):
            if isinstance(part, str):
                messages_content.append({"type": "text", "text": part})
                continue

            encoded = base64.b64encode(part).decode("utf-8")
            messages_content.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:image/jpeg;base64,{encoded}",
                        "detail": "low",
                    },
                }
            )
        try:
            runtime_options = dict(self.genai_config.runtime_options)

            if enable_thinking is not None:
                extra_body = runtime_options.get("extra_body")
                extra_body = dict(extra_body) if isinstance(extra_body, dict) else {}
                extra_body["enable_thinking"] = enable_thinking
                runtime_options["extra_body"] = extra_body

            request_params = {
                "model": self.genai_config.model,
                "messages": [
                    {
                        "role": "user",
                        "content": messages_content,
                    },
                ],
                "timeout": timeout if timeout is not None else self.timeout,
                **runtime_options,
            }
            if response_format:
                # OpenAI strict mode requires additionalProperties: false on the schema
                if response_format.get("type") == "json_schema" and response_format.get(
                    "json_schema", {}
                ).get("strict"):
                    schema = response_format.get("json_schema", {}).get("schema")
                    if isinstance(schema, dict):
                        schema["additionalProperties"] = False
                request_params["response_format"] = response_format

            provider = (
                self.provider.with_options(max_retries=max_retries)
                if max_retries is not None
                else self.provider
            )
            result = provider.chat.completions.create(**request_params)

            if (
                result is not None
                and hasattr(result, "choices")
                and len(result.choices) > 0
            ):
                message = result.choices[0].message
                content = message.content

                if not content:
                    # When reasoning is enabled for some OpenAI backends the actual response
                    # is incorrectly placed in reasoning_content instead of content.
                    # This is buggy/incorrect behavior — reasoning should not be
                    # enabled for these models.
                    reasoning_content = getattr(message, "reasoning_content", None)
                    if reasoning_content:
                        logger.warning(
                            "Response content was empty but reasoning_content was provided; "
                            "reasoning appears to be enabled and should be disabled for this model."
                        )
                        content = reasoning_content

                return str(content.strip()) if content else None
            return None
        except (TimeoutException, Exception) as e:
            logger.warning("OpenAI returned an error: %s", str(e))
            return None

    @property
    def supports_transcription(self) -> bool:
        """OpenAI exposes /v1/audio/transcriptions for its speech models."""
        return True

    def _resolve_transcription_route(self) -> tuple[str, str | None]:
        """Resolve the transcription protocol and optional explicit endpoint."""
        configured = getattr(
            self.genai_config,
            "transcription_protocol",
            GenAITranscriptionProtocolEnum.auto,
        )
        if isinstance(configured, GenAITranscriptionProtocolEnum):
            configured_protocol = configured.value
        else:
            configured_protocol = str(configured or "auto")

        configured_endpoint = getattr(self.genai_config, "transcription_endpoint", None)
        explicit_endpoint = (
            configured_endpoint.strip()
            if isinstance(configured_endpoint, str) and configured_endpoint.strip()
            else None
        )
        base_url = self.genai_config.base_url

        if configured_protocol == GenAITranscriptionProtocolEnum.openai.value:
            return "openai", explicit_endpoint
        if (
            configured_protocol
            == GenAITranscriptionProtocolEnum.dashscope_multimodal.value
        ):
            endpoint = explicit_endpoint or _dashscope_endpoint_from_base_url(base_url)
            return "dashscope_multimodal", endpoint

        # auto: honor an explicit endpoint, otherwise keep the legacy Token Plan
        # detection for existing configurations.
        token_plan_endpoint = _token_plan_asr_endpoint(base_url)
        if explicit_endpoint:
            if token_plan_endpoint or _TOKEN_PLAN_ASR_PATH in explicit_endpoint:
                return "dashscope_multimodal", explicit_endpoint
            return "openai", explicit_endpoint
        if token_plan_endpoint:
            return "dashscope_multimodal", token_plan_endpoint
        return "openai", None

    def _logged_transcription_route(self, protocol: str, endpoint: str | None) -> None:
        route = (protocol, endpoint)
        if getattr(self, "_transcription_route_logged", None) == route:
            return
        self._transcription_route_logged = route
        logger.info(
            "Using transcription protocol=%s endpoint=%s",
            protocol,
            _safe_endpoint_for_log(endpoint),
        )

    def _run_transcription_attempts(
        self,
        protocol: str,
        endpoint: str | None,
        operation: Any,
    ) -> str | None:
        """Run a transcription attempt with classified, bounded retries."""
        api_key = self.genai_config.api_key
        for attempt in range(1, _TRANSCRIPTION_MAX_ATTEMPTS + 1):
            try:
                return cast(str | None, operation())
            except Exception as exc:
                status_code, category, detail = _classify_transcription_exception(
                    exc, api_key
                )
                logger.warning(
                    "Transcription request failed: protocol=%s endpoint=%s "
                    "category=%s status=%s attempt=%d/%d detail=%s",
                    protocol,
                    _safe_endpoint_for_log(endpoint),
                    category,
                    status_code
                    if status_code is not None
                    else "timeout"
                    if category == "timeout"
                    else "none",
                    attempt,
                    _TRANSCRIPTION_MAX_ATTEMPTS,
                    detail or category,
                )
                if not _is_retryable_transcription_error(status_code, category):
                    return None
                if attempt >= _TRANSCRIPTION_MAX_ATTEMPTS:
                    return None
                time.sleep(_TRANSCRIPTION_RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1)))
        return None

    def _transcribe_token_plan(
        self,
        endpoint: str,
        audio: bytes,
        language: str | None,
        mime_type: str,
    ) -> str | None:
        """Transcribe audio through the DashScope protocol used by Token Plan."""
        encoded = base64.b64encode(audio).decode("utf-8")
        audio_format = _audio_format_from_mime_type(mime_type)
        parameters: dict[str, Any] = {"format": audio_format}
        if language:
            parameters["language_hints"] = [language]

        payload = {
            "model": self.genai_config.model,
            "input": {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "input_audio",
                                "input_audio": {
                                    "data": f"data:{mime_type};base64,{encoded}"
                                },
                            }
                        ],
                    }
                ]
            },
            "parameters": parameters,
        }

        def request() -> str | None:
            response = httpx.post(
                endpoint,
                headers={
                    "Authorization": f"Bearer {self.genai_config.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=self.timeout,
            )
            response.raise_for_status()
            try:
                response_payload = response.json()
            except Exception:
                logger.warning(
                    "Transcription response failed to parse: protocol=dashscope_multimodal endpoint=%s",
                    _safe_endpoint_for_log(endpoint),
                )
                return None
            text = _dashscope_transcription_text(response_payload)
            if not text:
                logger.warning(
                    "Transcription response contained no text: protocol=dashscope_multimodal endpoint=%s",
                    _safe_endpoint_for_log(endpoint),
                )
            return text

        return self._run_transcription_attempts(
            "dashscope_multimodal", endpoint, request
        )

    def _transcribe_openai_endpoint(
        self,
        endpoint: str,
        audio: bytes,
        language: str | None,
        mime_type: str,
    ) -> str | None:
        """Transcribe via an explicit OpenAI-compatible endpoint URL."""
        headers: dict[str, str] = {}
        if self.genai_config.api_key:
            headers["Authorization"] = f"Bearer {self.genai_config.api_key}"
        data: dict[str, str] = {
            "model": self.genai_config.model,
            "response_format": "text",
        }
        if language:
            data["language"] = language
        files = {"file": ("audio.wav", audio, mime_type)}

        def request() -> str | None:
            response = httpx.post(
                endpoint,
                headers=headers,
                data=data,
                files=files,
                timeout=self.timeout,
            )
            response.raise_for_status()
            text = getattr(response, "text", None)
            if isinstance(text, str) and text.strip():
                return text.strip()
            try:
                payload = response.json()
            except Exception:
                return None
            if isinstance(payload, str):
                return payload.strip() or None
            if isinstance(payload, dict):
                value = payload.get("text")
                return (
                    value.strip() if isinstance(value, str) and value.strip() else None
                )
            return None

        return self._run_transcription_attempts("openai", endpoint, request)

    def _transcribe_openai_sdk(
        self,
        audio: bytes,
        language: str | None,
        mime_type: str,
    ) -> str | None:
        """Transcribe via the OpenAI SDK audio/transcriptions route."""
        # runtime_options are chat-completion parameters; the transcriptions
        # endpoint rejects unknown fields, so they are deliberately not splatted
        # in here the way _send() does.
        request_params: dict[str, Any] = {
            "model": self.genai_config.model,
            "file": ("audio.wav", audio, mime_type),
            "response_format": "text",
            "timeout": self.timeout,
        }
        if language:
            if (
                self.genai_config.model.strip()
                .lower()
                .startswith(_LANGUAGES_ARRAY_MODEL_PREFIX)
            ):
                # not a typed parameter on the SDK method, so it has to ride
                # along in extra_body
                request_params["extra_body"] = {"languages": [language]}
            else:
                request_params["language"] = language

        result = self.provider.audio.transcriptions.create(**request_params)
        # response_format="text" yields a bare string, but some compatible
        # servers still return the object form
        text = result if isinstance(result, str) else getattr(result, "text", None)
        return text.strip() if text else None

    def transcribe(
        self,
        audio: bytes,
        language: str | None = None,
        mime_type: str = "audio/wav",
    ) -> str | None:
        """Transcribe audio via explicit protocol or legacy compatibility route."""
        protocol, endpoint = self._resolve_transcription_route()
        self._logged_transcription_route(protocol, endpoint)

        if protocol == "dashscope_multimodal":
            if not endpoint:
                logger.warning(
                    "Transcription protocol=dashscope_multimodal has no endpoint; "
                    "configure transcription_endpoint or base_url"
                )
                return None
            return self._transcribe_token_plan(endpoint, audio, language, mime_type)
        if endpoint:
            return self._transcribe_openai_endpoint(
                endpoint, audio, language, mime_type
            )
        return self._run_transcription_attempts(
            "openai",
            None,
            lambda: self._transcribe_openai_sdk(audio, language, mime_type),
        )

    def list_models(self) -> list[str]:
        """Return available model IDs from the OpenAI-compatible API."""
        try:
            return sorted(m.id for m in self.provider.models.list().data)
        except Exception as e:
            logger.warning("Failed to list OpenAI models: %s", e)
            return []

    def get_context_size(self) -> int:
        """Get the context window size for OpenAI."""
        if self.context_size is not None:
            return self.context_size

        # First check provider_options for manually specified context size
        # This is necessary for llama.cpp and other OpenAI-compatible servers
        # that don't expose the configured runtime context size in the API response
        if "context_size" in self.genai_config.provider_options:
            self.context_size = self.genai_config.provider_options["context_size"]
            logger.debug(
                f"Using context size {self.context_size} from provider_options for model {self.genai_config.model}"
            )
            return self.context_size

        try:
            models = self.provider.models.list()
            for model in models.data:
                if model.id == self.genai_config.model:
                    context_size = _context_size_from_model(model)
                    if context_size:
                        self.context_size = context_size
                        logger.debug(
                            f"Retrieved context size {self.context_size} for model {self.genai_config.model}"
                        )
                        return self.context_size

        except Exception as e:
            logger.debug(
                f"Failed to fetch model context size from API: {e}, using default"
            )

        # Default to 128K for ChatGPT models, 8K for others
        model_name = self.genai_config.model.lower()
        if "gpt" in model_name:
            self.context_size = 128000
        else:
            self.context_size = 8192

        logger.debug(
            f"Using default context size {self.context_size} for model {self.genai_config.model}"
        )
        return self.context_size

    def get_chat_model_endpoint(
        self, model: str | None = None
    ) -> dict[str, Any] | None:
        """Expose the OpenAI chat endpoint to the harness sidecar."""
        api_key = self.genai_config.api_key

        if not api_key:
            return None

        return {
            "base_url": (
                self.genai_config.base_url or "https://api.openai.com/v1"
            ).rstrip("/"),
            "model": model or self.genai_config.model,
            "api_key": str(api_key),
        }

    def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = "auto",
        enable_thinking: bool | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """
        Send chat messages to OpenAI with optional tool definitions.

        Implements function calling/tool usage for OpenAI models. The OpenAI
        chat completions API does not expose a per-request thinking toggle,
        so ``enable_thinking`` is accepted for interface parity and ignored.
        """
        try:
            openai_tool_choice = None
            if tool_choice:
                if tool_choice == "none":
                    openai_tool_choice = "none"
                elif tool_choice == "auto":
                    openai_tool_choice = "auto"
                elif tool_choice == "required":
                    openai_tool_choice = "required"

            request_params = {
                "model": model or self.genai_config.model,
                "messages": messages,
                "timeout": self.timeout,
                **self.genai_config.runtime_options,
            }

            if tools:
                request_params["tools"] = tools
                if openai_tool_choice is not None:
                    request_params["tool_choice"] = openai_tool_choice

            if isinstance(self.genai_config.provider_options, dict):
                excluded_options = {"context_size"}
                provider_opts = {
                    k: v
                    for k, v in self.genai_config.provider_options.items()
                    if k not in excluded_options
                }
                request_params.update(provider_opts)

            result = self.provider.chat.completions.create(**request_params)

            if (
                result is None
                or not hasattr(result, "choices")
                or len(result.choices) == 0
            ):
                return {
                    "content": None,
                    "tool_calls": None,
                    "finish_reason": "error",
                }

            choice = result.choices[0]
            message = choice.message
            content = message.content.strip() if message.content else None
            raw_reasoning = getattr(message, "reasoning_content", None) or getattr(
                message, "reasoning", None
            )
            reasoning = raw_reasoning.strip() if raw_reasoning else None

            tool_calls = None
            if message.tool_calls:
                tool_calls = []
                for tool_call in message.tool_calls:
                    try:
                        arguments = json.loads(tool_call.function.arguments)
                    except (json.JSONDecodeError, AttributeError) as e:
                        logger.warning(
                            f"Failed to parse tool call arguments: {e}, "
                            f"tool: {tool_call.function.name if hasattr(tool_call.function, 'name') else 'unknown'}"
                        )
                        arguments = {}

                    tool_calls.append(
                        {
                            "id": tool_call.id if hasattr(tool_call, "id") else "",
                            "name": tool_call.function.name
                            if hasattr(tool_call.function, "name")
                            else "",
                            "arguments": arguments,
                        }
                    )

            finish_reason = "error"
            if hasattr(choice, "finish_reason") and choice.finish_reason:
                finish_reason = choice.finish_reason
            elif tool_calls:
                finish_reason = "tool_calls"
            elif content:
                finish_reason = "stop"

            return {
                "content": content,
                "reasoning": reasoning,
                "tool_calls": tool_calls,
                "finish_reason": finish_reason,
            }

        except TimeoutException as e:
            logger.warning("OpenAI request timed out: %s", str(e))
            return {
                "content": None,
                "reasoning": None,
                "tool_calls": None,
                "finish_reason": "error",
            }
        except Exception as e:
            logger.warning("OpenAI returned an error: %s", str(e))
            return {
                "content": None,
                "reasoning": None,
                "tool_calls": None,
                "finish_reason": "error",
            }

    async def chat_with_tools_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = "auto",
        enable_thinking: bool | None = None,
        model: str | None = None,
    ) -> AsyncGenerator[tuple[str, Any], None]:
        """
        Stream chat with tools; yields content deltas then final message.

        Implements streaming function calling/tool usage for OpenAI models.
        The OpenAI chat completions API does not expose a per-request thinking
        toggle, so ``enable_thinking`` is accepted for interface parity and
        ignored.
        """
        try:
            openai_tool_choice = None
            if tool_choice:
                if tool_choice == "none":
                    openai_tool_choice = "none"
                elif tool_choice == "auto":
                    openai_tool_choice = "auto"
                elif tool_choice == "required":
                    openai_tool_choice = "required"

            request_params = {
                "model": model or self.genai_config.model,
                "messages": messages,
                "timeout": self.timeout,
                "stream": True,
                "stream_options": {"include_usage": True},
                **self.genai_config.runtime_options,
            }

            if tools:
                request_params["tools"] = tools
                if openai_tool_choice is not None:
                    request_params["tool_choice"] = openai_tool_choice

            if isinstance(self.genai_config.provider_options, dict):
                excluded_options = {"context_size"}
                provider_opts = {
                    k: v
                    for k, v in self.genai_config.provider_options.items()
                    if k not in excluded_options
                }
                request_params.update(provider_opts)

            # Use streaming API
            content_parts: list[str] = []
            reasoning_parts: list[str] = []
            tool_calls_by_index: dict[int, dict[str, Any]] = {}
            finish_reason = "stop"
            usage_stats: dict[str, Any] | None = None

            # Exiting these blocks, including when the caller disconnects and
            # the generator is cancelled, closes the response and its connection
            async with (
                self._init_async_provider() as client,
                await client.chat.completions.create(**request_params) as stream,
            ):
                async for chunk in stream:
                    chunk_usage = getattr(chunk, "usage", None)
                    if chunk_usage is not None:
                        usage_stats = _stats_from_openai_usage(chunk_usage)

                    if not chunk or not chunk.choices:
                        continue

                    choice = chunk.choices[0]
                    delta = choice.delta

                    # Check for finish reason
                    if choice.finish_reason:
                        finish_reason = choice.finish_reason

                    # Extract reasoning deltas (reasoning_content or reasoning,
                    # depending on the server)
                    reasoning_delta = getattr(
                        delta, "reasoning_content", None
                    ) or getattr(delta, "reasoning", None)
                    if reasoning_delta:
                        reasoning_parts.append(reasoning_delta)
                        yield ("reasoning_delta", reasoning_delta)

                    # Extract content deltas
                    if delta.content:
                        content_parts.append(delta.content)
                        yield ("content_delta", delta.content)

                    # Extract tool calls
                    if delta.tool_calls:
                        for tc in delta.tool_calls:
                            idx = tc.index
                            fn = tc.function

                            if idx not in tool_calls_by_index:
                                tool_calls_by_index[idx] = {
                                    "id": tc.id or "",
                                    "name": fn.name if fn and fn.name else "",
                                    "arguments": "",
                                }

                            t = tool_calls_by_index[idx]
                            if tc.id:
                                t["id"] = tc.id
                            if fn and fn.name:
                                t["name"] = fn.name
                            if fn and fn.arguments:
                                t["arguments"] += fn.arguments

            # Build final message
            full_content = "".join(content_parts).strip() or None
            full_reasoning = "".join(reasoning_parts).strip() or None

            # Convert tool calls to list format
            tool_calls_list = None
            if tool_calls_by_index:
                tool_calls_list = []
                for tc in tool_calls_by_index.values():
                    try:
                        # Parse accumulated arguments as JSON
                        parsed_args = json.loads(tc["arguments"] or "{}")
                    except (json.JSONDecodeError, ValueError):
                        logger.warning(
                            "Failed to parse streamed tool call arguments for %s",
                            tc["name"],
                        )
                        parsed_args = {}

                    # Downstream (ToolCall model) requires a dict; never leak a
                    # partial/invalid arguments string.
                    if not isinstance(parsed_args, dict):
                        parsed_args = {}

                    tool_calls_list.append(
                        {
                            "id": tc["id"],
                            "name": tc["name"],
                            "arguments": parsed_args,
                        }
                    )
                finish_reason = "tool_calls"

            if usage_stats is not None:
                yield ("stats", usage_stats)

            yield (
                "message",
                {
                    "content": full_content,
                    "reasoning": full_reasoning,
                    "tool_calls": tool_calls_list,
                    "finish_reason": finish_reason,
                },
            )

        except TimeoutException as e:
            logger.warning("OpenAI streaming request timed out: %s", str(e))
            yield (
                "message",
                {
                    "content": None,
                    "reasoning": None,
                    "tool_calls": None,
                    "finish_reason": "error",
                },
            )
        except Exception as e:
            logger.warning("OpenAI streaming returned an error: %s", str(e))
            yield (
                "message",
                {
                    "content": None,
                    "reasoning": None,
                    "tool_calls": None,
                    "finish_reason": "error",
                },
            )
