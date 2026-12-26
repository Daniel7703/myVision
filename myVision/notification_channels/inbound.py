"""Telegram inbound command receiver.

Every channel that enables inbound owns one daemon thread that long-polls the
Telegram Bot API for updates. A message is only accepted when its sender is on
the allowlist of the channel and it was posted in the chat the channel is bound
to, and only when it carries text. Everything else is dropped without a reply
and without reaching the agent.

An accepted command drives the existing chat agent: the receiver builds a
synthetic request for the service identity of the channel and runs
``myVision.api.chat.chat_completion`` on the event loop the FastAPI lifespan
recorded. Write tools still pause for approval, and the decisions are collected
in the channel with ``/approve`` and ``/reject``. Every reply leaves through the
outbound path of the channel itself, so the receiver never talks to the platform
to answer a command.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import requests
from starlette.requests import Request as StarletteRequest

from myVision.api.defs.request.chat_body import ChatCompletionRequest, ChatMessage
from myVision.notification_channels.actions import (
    ChannelAction,
    ChannelActionRequest,
    ChannelActionResult,
)
from myVision.notification_channels.senders import (
    DEFAULT_TELEGRAM_BASE_URL,
    REQUEST_TIMEOUT_SECONDS,
    SessionFactory,
    default_session_factory,
)

logger = logging.getLogger(__name__)

# Telegram rejects a message longer than this, so a longer reply is split.
TELEGRAM_MESSAGE_LIMIT = 4096

# Seconds the Bot API holds an empty getUpdates request open before it answers.
POLL_TIMEOUT_SECONDS = 25

# Seconds to wait before the second poll attempt after a failure.
BACKOFF_INITIAL_SECONDS = 1.0

# Upper bound of the wait between two poll attempts.
BACKOFF_MAX_SECONDS = 60.0

# Longest time stop() waits for the poll thread to leave its current request.
STOP_TIMEOUT_SECONDS = 5.0

# Only plain messages are polled for: commands and replies arrive as messages.
ALLOWED_UPDATES = ("message",)

# Identity every channel session is owned by, and the path its synthetic
# request is built for.
SERVICE_USER_PREFIX = "channel:"
COMPLETION_PATH = "/chat/completion"

# Longest id the chat conversation table stores.
MAX_CONVERSATION_ID_LENGTH = 32

# Longest owner the chat conversation table stores.
MAX_USERNAME_LENGTH = 30

# Short digest that keeps two long channel names apart once they are cut.
USERNAME_DIGEST_LENGTH = 8

NEW_COMMAND = "/new"
APPROVE_COMMAND = "/approve"
REJECT_COMMAND = "/reject"

BUSY_REPLY = (
    "The previous command is still being processed. Wait for its reply before "
    "sending another one."
)
NEW_CONVERSATION_REPLY = "Started a new conversation."
INVALID_NUMBER_REPLY = (
    "That approval number is invalid or no longer pending, so nothing was changed."
)
APPROVAL_HEADER = "Approval is required before these tools run:"
APPROVAL_HINT = "Reply /approve <number> or /reject <number>."
AGENT_FAILURE_REPLY = "The chat agent could not process this command."
AGENT_UNAVAILABLE_REPLY = "The chat agent is not available right now."
CONVERSATION_CONFLICT_REPLY = "The channel conversation is not available."
EMPTY_ANSWER_REPLY = "The chat agent returned no answer."

# Origin every reply of the receiver carries, so a delivery record shows where
# the text came from.
INBOUND_ORIGIN = "inbound"

Decision = Literal["approve", "reject"]


class InboundPollError(Exception):
    """One poll attempt failed.

    The text is a readable reason that never holds a credential, a request URL
    or a raw platform error.
    """


class ConversationOwnershipError(Exception):
    """The deterministic conversation id belongs to another identity."""


@dataclass(frozen=True)
class InboundSettings:
    """What the receiver of one channel needs to poll and to filter.

    Attributes:
        name: Name of the channel instance.
        bot_token: Credential the Bot API requests are made with.
        chat_id: Chat the channel is bound to. Only messages of this chat are
            accepted and every reply is sent to it.
        api_base_url: Base URL of the Bot API.
        allowed_senders: Platform sender ids that may send commands.
    """

    name: str
    bot_token: str
    chat_id: str
    api_base_url: str
    allowed_senders: frozenset[str]


def build_inbound_settings(
    name: str, credentials: Mapping[str, Any], inbound: Any
) -> InboundSettings | None:
    """Return what the receiver of a channel needs, None when it cannot poll.

    Args:
        name: Name of the channel instance.
        credentials: Configured credentials of the channel instance.
        inbound: Inbound block of the channel instance.

    Returns:
        The settings, or None when inbound is off or a credential the receiver
        needs is not configured.
    """
    if not bool(getattr(inbound, "enabled", False)):
        return None

    token = credentials.get("bot_token")
    chat_id = credentials.get("chat_id")

    if not isinstance(token, str) or not token:
        return None

    if not isinstance(chat_id, str) or not chat_id:
        return None

    base_url = credentials.get("api_base_url")
    senders = getattr(inbound, "allowed_senders", None) or []

    return InboundSettings(
        name=name,
        bot_token=token,
        chat_id=chat_id,
        api_base_url=(
            base_url
            if isinstance(base_url, str) and base_url
            else DEFAULT_TELEGRAM_BASE_URL
        ),
        allowed_senders=frozenset(
            str(sender).strip() for sender in senders if str(sender).strip()
        ),
    )


def service_username(name: str) -> str:
    """Return the chat identity the conversations of a channel belong to.

    Args:
        name: Name of the channel instance.

    Returns:
        ``channel:<name>``, shortened with a digest of the name when the owner
        column of the chat conversation table is too short for it.
    """
    username = f"{SERVICE_USER_PREFIX}{name}"

    if len(username) <= MAX_USERNAME_LENGTH:
        return username

    digest = hashlib.sha256(name.encode()).hexdigest()[:USERNAME_DIGEST_LENGTH]
    keep = MAX_USERNAME_LENGTH - len(SERVICE_USER_PREFIX) - USERNAME_DIGEST_LENGTH - 1
    return f"{SERVICE_USER_PREFIX}{name[:keep]}-{digest}"


def conversation_id_for(name: str, chat_id: str) -> str:
    """Return the conversation id of a channel session.

    The id only depends on the channel and the chat it is bound to, so the same
    session keeps the same conversation across restarts.
    """
    digest = hashlib.sha256(f"{name}\n{chat_id}".encode()).hexdigest()
    return digest[:MAX_CONVERSATION_ID_LENGTH]


def split_for_telegram(text: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> list[str]:
    """Split a reply into parts the platform accepts without losing content.

    Args:
        text: The reply to send.
        limit: Longest part the platform accepts.

    Returns:
        The parts in order. Joining them returns the original text.
    """
    if len(text) <= limit:
        return [text]

    parts: list[str] = []
    remaining = text

    while len(remaining) > limit:
        window = remaining[:limit]
        cut = window.rfind("\n")

        if cut <= 0:
            cut = window.rfind(" ")

        if cut <= 0:
            cut = limit
        else:
            # the separator stays with the part that ends there
            cut += 1

        parts.append(remaining[:cut])
        remaining = remaining[cut:]

    parts.append(remaining)
    return parts


_runtime_lock = threading.Lock()
_runtime_app: Any = None
_runtime_loop: asyncio.AbstractEventLoop | None = None


def record_agent_runtime(app: Any, loop: asyncio.AbstractEventLoop) -> None:
    """Record the application and event loop inbound commands run on.

    Args:
        app: The Frigate application the chat agent reads its config from.
        loop: The event loop the chat completion runs on.
    """
    global _runtime_app, _runtime_loop

    with _runtime_lock:
        _runtime_app = app
        _runtime_loop = loop


def clear_agent_runtime() -> None:
    """Forget the recorded application and event loop."""
    global _runtime_app, _runtime_loop

    with _runtime_lock:
        _runtime_app = None
        _runtime_loop = None


def _agent_runtime() -> tuple[Any, asyncio.AbstractEventLoop] | None:
    """Return the recorded application and loop, None when there is none."""
    with _runtime_lock:
        if _runtime_app is None or _runtime_loop is None:
            return None

        if _runtime_loop.is_closed():
            return None

        return _runtime_app, _runtime_loop


def _load_chat_completion() -> Callable[..., Awaitable[Any]]:
    """Return the chat completion entry point, imported on first use.

    The chat module pulls in the whole agent stack, so it is imported here
    instead of at module level: the channel layer is imported long before the
    API is built.
    """
    from myVision.api.chat import chat_completion

    return chat_completion


def _ensure_conversation(conversation_id: str, username: str) -> None:
    """Create the channel conversation when it does not exist yet.

    Args:
        conversation_id: Deterministic id of the channel session.
        username: Service identity the conversation belongs to.

    Raises:
        ConversationOwnershipError: The id exists and belongs to somebody else.
    """
    from myVision.chat.persistence import chat_atomic, now
    from myVision.models import ChatConversation

    with chat_atomic():
        existing = ChatConversation.get_or_none(ChatConversation.id == conversation_id)

        if existing is not None:
            if existing.user != username:
                raise ConversationOwnershipError(conversation_id)

            return

        created_at = now()
        ChatConversation.create(
            id=conversation_id,
            user=username,
            title=None,
            frozen_at=created_at,
            created_at=created_at,
            updated_at=created_at,
        )


def _enabled_cameras(app: Any) -> list[str]:
    """Return every enabled camera, which is the scope of an inbound command."""
    config = getattr(app, "frigate_config", None)
    cameras = getattr(config, "cameras", None) or {}

    return sorted(
        name
        for name, camera in cameras.items()
        if bool(getattr(camera, "enabled", True))
    )


def _synthetic_request(app: Any, username: str) -> StarletteRequest:
    """Build the in-process request an inbound command runs against.

    The request is only built inside the process and its identity is fixed to
    the service identity of the channel, so nothing external can choose it.
    """
    scope: dict[str, Any] = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": COMPLETION_PATH,
        "raw_path": COMPLETION_PATH.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"remote-user", username.encode()),
            (b"remote-role", b"admin"),
        ],
        "app": app,
        "client": None,
        "server": None,
    }

    return StarletteRequest(scope)


@dataclass(frozen=True)
class _PendingCall:
    """One write tool call that waits for a decision."""

    call_id: str
    name: str


@dataclass(frozen=True)
class _Outcome:
    """What one agent run produced.

    Attributes:
        answer: Text to reply with when the run ended.
        pending: Write tool calls the run paused on.
    """

    answer: str = ""
    pending: tuple[_PendingCall, ...] = ()


def _outcome_from_response(response: Any) -> _Outcome:
    """Turn a chat completion response into what the channel replies with."""
    status = int(getattr(response, "status_code", 500) or 500)
    raw = getattr(response, "body", b"") or b""
    payload: dict[str, Any] = {}

    if isinstance(raw, (bytes, bytearray)):
        try:
            decoded = json.loads(bytes(raw))
        except (TypeError, ValueError):
            decoded = None

        if isinstance(decoded, dict):
            payload = decoded

    if status >= 400 or payload.get("error") is not None:
        return _Outcome(answer=AGENT_FAILURE_REPLY)

    message = payload.get("message")
    message = message if isinstance(message, dict) else {}

    if payload.get("finish_reason") == "approval_required":
        calls = message.get("tool_calls")
        pending = tuple(
            _PendingCall(call_id=str(call["id"]), name=str(call["name"]))
            for call in (calls if isinstance(calls, list) else [])
            if isinstance(call, dict) and call.get("id") and call.get("name")
        )

        if pending:
            return _Outcome(pending=pending)

        return _Outcome(answer=EMPTY_ANSWER_REPLY)

    content = message.get("content")
    # the answer is relayed as the agent produced it, so splitting it later
    # cannot lose anything
    answer = content if isinstance(content, str) else ""

    return _Outcome(answer=answer if answer.strip() else EMPTY_ANSWER_REPLY)


async def _run_command(
    app: Any,
    name: str,
    username: str,
    conversation_id: str,
    body: ChatCompletionRequest,
) -> _Outcome:
    """Run one command against the chat agent and return what to reply with."""
    try:
        await asyncio.to_thread(_ensure_conversation, conversation_id, username)
        completion = _load_chat_completion()
        response = await completion(
            request=_synthetic_request(app, username),
            body=body,
            allowed_cameras=_enabled_cameras(app),
        )
    except ConversationOwnershipError:
        logger.warning(
            "The conversation of channel %s belongs to another identity", name
        )
        return _Outcome(answer=CONVERSATION_CONFLICT_REPLY)
    except Exception as err:
        # the text of the error can carry a URL or a credential of the layer
        # that failed, so only the type of the error is logged
        logger.warning(
            "An inbound command of channel %s failed: %s", name, type(err).__name__
        )
        return _Outcome(answer=AGENT_FAILURE_REPLY)

    return _outcome_from_response(response)


def _parse_command(text: str) -> tuple[str, str]:
    """Return the command word and its argument, empty for a plain message."""
    stripped = text.strip()

    if not stripped.startswith("/"):
        return "", stripped

    head, _, rest = stripped.partition(" ")
    # Telegram appends the bot name to a command in a group chat
    return head.split("@", 1)[0].lower(), rest.strip()


def _approval_number(argument: str) -> int | None:
    """Return the approval number of a command argument, None when invalid."""
    if not argument.isdigit():
        return None

    number = int(argument)

    return number if number >= 1 else None


def _approval_listing(entries: list[tuple[int, str]]) -> str:
    """Return the readable list of the calls that wait for a decision."""
    lines = [APPROVAL_HEADER]
    lines.extend(f"{number}. {tool_name}" for number, tool_name in entries)
    lines.append("")
    lines.append(APPROVAL_HINT)
    return "\n".join(lines)


class InboundHost(Protocol):
    """What the receiver needs from the channel layer."""

    def submit(
        self, request: ChannelActionRequest, *, role: str | None = None
    ) -> ChannelActionResult:
        """Submit one action for one channel."""
        ...

    def report_inbound_running(self, name: str, running: bool) -> None:
        """Record whether the inbound receiver of a channel is running."""
        ...

    def report_inbound_error(self, name: str, reason: str | None) -> None:
        """Record the last readable inbound error of a channel."""
        ...


@dataclass
class _Session:
    """State of the one conversation a channel session drives.

    Attributes:
        conversation_id: Conversation the next command continues.
        busy: Whether a command is still being processed.
        pending: Approval number to tool call id of the calls that wait for a
            decision.
        pending_names: Tool name of every call that waits for a decision.
        decisions: Decisions already given for the paused run, keyed by call id.
        next_number: Number the next call that waits for a decision gets.
    """

    conversation_id: str
    busy: bool = False
    pending: dict[int, str] = field(default_factory=dict)
    pending_names: dict[str, str] = field(default_factory=dict)
    decisions: dict[str, Decision] = field(default_factory=dict)
    next_number: int = 1


class TelegramInboundReceiver:
    """Long-polls one Telegram channel and drives the chat agent with commands.

    The receiver owns one daemon thread. Polling and command handling never
    block each other: a command runs on the recorded event loop, so the next
    message is still polled while a run is in flight and a second command is
    answered with a readable refusal instead of being queued.
    """

    def __init__(
        self,
        settings: InboundSettings,
        host: InboundHost,
        *,
        session_factory: SessionFactory = default_session_factory,
        poll_timeout: float = POLL_TIMEOUT_SECONDS,
        backoff_initial: float = BACKOFF_INITIAL_SECONDS,
        backoff_max: float = BACKOFF_MAX_SECONDS,
        stop_event: threading.Event | None = None,
    ) -> None:
        """Create the receiver of one channel.

        Args:
            settings: Credentials, bound chat and allowlist of the channel.
            host: Channel layer the replies and the status reports go to.
            session_factory: Builds the HTTP session of the poll requests.
                Injectable for tests.
            poll_timeout: Seconds the platform holds an empty poll open.
            backoff_initial: Seconds to wait before the second poll attempt.
            backoff_max: Upper bound of the wait between two poll attempts.
            stop_event: Event that ends the poll loop. Injectable for tests.
        """
        self._settings = settings
        self._host = host
        self._session_factory = session_factory
        self._poll_timeout = poll_timeout
        self._backoff_initial = backoff_initial
        self._backoff_max = backoff_max
        self._stop = stop_event if stop_event is not None else threading.Event()
        self._lock = threading.Lock()
        self._username = service_username(settings.name)
        self._session = _Session(
            conversation_id=conversation_id_for(settings.name, settings.chat_id)
        )
        self._offset = 0
        self._http: requests.Session | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the poll thread if it is not running yet."""
        if self._thread is not None:
            return

        self._host.report_inbound_running(self._settings.name, True)
        self._thread = threading.Thread(
            target=self._run,
            name=f"notification-channel-inbound-{self._settings.name}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = STOP_TIMEOUT_SECONDS) -> None:
        """Stop the poll thread and wait for it to leave its request.

        Args:
            timeout: Longest time to wait for the thread to finish.
        """
        self._stop.set()
        thread, self._thread = self._thread, None

        if thread is not None:
            thread.join(timeout)

            if thread.is_alive():
                logger.warning(
                    "The inbound receiver of channel %s did not stop within %s seconds",
                    self._settings.name,
                    timeout,
                )

        self._host.report_inbound_running(self._settings.name, False)

    def _run(self) -> None:
        """Poll until the receiver is stopped, backing off after a failure."""
        backoff = self._backoff_initial

        while not self._stop.is_set():
            reason: str | None

            try:
                updates = self._poll()
            except InboundPollError as err:
                reason = str(err)
            except Exception as err:
                reason = f"unexpected inbound error: {type(err).__name__}"
            else:
                reason = None

            if reason is not None:
                self._host.report_inbound_error(self._settings.name, reason)
                logger.warning(
                    "The inbound receiver of channel %s failed: %s",
                    self._settings.name,
                    reason,
                )

                if self._stop.wait(backoff):
                    break

                backoff = min(backoff * 2, self._backoff_max)
                continue

            backoff = self._backoff_initial
            self._host.report_inbound_error(self._settings.name, None)

            for update in updates:
                if self._stop.is_set():
                    break

                self._advance_offset(update)

                try:
                    self._handle_update(update)
                except Exception as err:
                    # one update must never stop the receiver, and its text can
                    # carry the message body
                    logger.warning(
                        "The inbound receiver of channel %s could not handle an "
                        "update: %s",
                        self._settings.name,
                        type(err).__name__,
                    )

        self._host.report_inbound_running(self._settings.name, False)

    def _poll(self) -> list[dict[str, Any]]:
        """Return the updates of one long poll."""
        session = self._http_session()
        base = self._settings.api_base_url.rstrip("/")
        params: dict[str, str | int] = {
            "offset": self._offset,
            "timeout": int(self._poll_timeout),
            "allowed_updates": json.dumps(list(ALLOWED_UPDATES)),
        }

        try:
            response = session.request(
                "GET",
                f"{base}/bot{self._settings.bot_token}/getUpdates",
                params=params,
                timeout=(
                    REQUEST_TIMEOUT_SECONDS,
                    self._poll_timeout + REQUEST_TIMEOUT_SECONDS,
                ),
            )
        except requests.RequestException as err:
            # the text of the error carries the request URL, which holds the
            # bot token
            raise InboundPollError(
                f"telegram request failed: {type(err).__name__}"
            ) from None

        if response.status_code >= 400:
            raise InboundPollError(
                "telegram rejected the update request with status "
                f"{response.status_code}"
            )

        try:
            body = response.json()
        except ValueError:
            raise InboundPollError(
                "telegram returned a response that is not JSON"
            ) from None

        if not isinstance(body, dict) or body.get("ok") is not True:
            raise InboundPollError("telegram did not accept the update request")

        result = body.get("result")

        if not isinstance(result, list):
            raise InboundPollError("telegram returned an unexpected update list")

        return [update for update in result if isinstance(update, dict)]

    def _http_session(self) -> requests.Session:
        if self._http is None:
            self._http = self._session_factory()

        return self._http

    def _advance_offset(self, update: dict[str, Any]) -> None:
        """Confirm an update so the platform never sends it again."""
        update_id = update.get("update_id")

        if isinstance(update_id, int) and not isinstance(update_id, bool):
            self._offset = max(self._offset, update_id + 1)

    def _handle_update(self, update: dict[str, Any]) -> None:
        """Handle one update: only allowlisted text in the bound chat counts."""
        message = update.get("message")

        if not isinstance(message, dict):
            return

        chat = message.get("chat")
        chat_id = chat.get("id") if isinstance(chat, dict) else None

        if chat_id is None or str(chat_id) != self._settings.chat_id:
            return

        sender = message.get("from")
        sender_id = sender.get("id") if isinstance(sender, dict) else None

        if sender_id is None or str(sender_id) not in self._settings.allowed_senders:
            return

        text = message.get("text")

        if not isinstance(text, str) or not text.strip():
            return

        self._handle_text(text)

    def _handle_text(self, text: str) -> None:
        """Run one accepted command of the channel session."""
        command, argument = _parse_command(text)

        if not self._claim():
            self._reply(BUSY_REPLY)
            return

        started = False

        try:
            if command == NEW_COMMAND:
                self._start_new_conversation()
            elif command in (APPROVE_COMMAND, REJECT_COMMAND):
                started = self._decide(command, argument)
            else:
                started = self._run_message(text)
        finally:
            if not started:
                self._release()

    def _claim(self) -> bool:
        """Take the session for one command, False while a run is in flight."""
        with self._lock:
            if self._session.busy:
                return False

            self._session.busy = True
            return True

    def _release(self) -> None:
        with self._lock:
            self._session.busy = False

    def _start_new_conversation(self) -> None:
        """Start a conversation that carries nothing of the previous one."""
        with self._lock:
            self._session.conversation_id = uuid.uuid4().hex
            self._clear_pending()

        self._reply(NEW_CONVERSATION_REPLY)

    def _clear_pending(self) -> None:
        """Drop every call that waited for a decision and every decision."""
        self._session.pending.clear()
        self._session.pending_names.clear()
        self._session.decisions.clear()
        self._session.next_number = 1

    def _decide(self, command: str, argument: str) -> bool:
        """Record one approval decision and resume the paused run."""
        number = _approval_number(argument)

        with self._lock:
            call_id = self._session.pending.get(number) if number is not None else None

            if call_id is None:
                decisions: dict[str, Decision] = {}
                conversation_id = ""
            else:
                decision: Decision = (
                    "approve" if command == APPROVE_COMMAND else "reject"
                )
                self._session.decisions[call_id] = decision
                decisions = dict(self._session.decisions)
                conversation_id = self._session.conversation_id

        if call_id is None:
            # an invalid or expired number must not change any pending state
            self._reply(INVALID_NUMBER_REPLY)
            return False

        return self._submit(
            conversation_id,
            ChatCompletionRequest(
                conversation_id=conversation_id,
                tool_decisions=decisions,
                stream=False,
                mode="full",
            ),
        )

    def _run_message(self, text: str) -> bool:
        """Send one text command to the agent as a new user message."""
        with self._lock:
            # a new command abandons the calls that waited for a decision
            self._clear_pending()
            conversation_id = self._session.conversation_id

        return self._submit(
            conversation_id,
            ChatCompletionRequest(
                conversation_id=conversation_id,
                message=ChatMessage(role="user", content=text),
                stream=False,
                mode="full",
            ),
        )

    def _submit(self, conversation_id: str, body: ChatCompletionRequest) -> bool:
        """Run one command on the recorded event loop and reply when it ends."""
        runtime = _agent_runtime()

        if runtime is None:
            self._reply(AGENT_UNAVAILABLE_REPLY)
            return False

        app, loop = runtime

        try:
            future = asyncio.run_coroutine_threadsafe(
                _run_command(
                    app,
                    self._settings.name,
                    self._username,
                    conversation_id,
                    body,
                ),
                loop,
            )
        except RuntimeError as err:
            logger.warning(
                "An inbound command of channel %s could not be scheduled: %s",
                self._settings.name,
                type(err).__name__,
            )
            self._reply(AGENT_UNAVAILABLE_REPLY)
            return False

        future.add_done_callback(self._finish)
        return True

    def _finish(self, future: Any) -> None:
        """Reply with what the run produced and free the session."""
        if future.cancelled():
            outcome = _Outcome(answer=AGENT_FAILURE_REPLY)
        else:
            try:
                outcome = future.result()
            except Exception as err:
                logger.warning(
                    "An inbound command of channel %s failed: %s",
                    self._settings.name,
                    type(err).__name__,
                )
                outcome = _Outcome(answer=AGENT_FAILURE_REPLY)

        text = self._apply_outcome(outcome)
        self._release()
        self._reply(text)

    def _apply_outcome(self, outcome: _Outcome) -> str:
        """Record what the run left pending and return the reply text."""
        if not outcome.pending:
            with self._lock:
                self._clear_pending()

            return outcome.answer

        with self._lock:
            known = set(self._session.pending.values())

            if not any(call.call_id in known for call in outcome.pending):
                # a pause of a later step: the numbering starts over
                self._clear_pending()

            awaiting = {call.call_id for call in outcome.pending}
            self._session.pending = {
                number: call_id
                for number, call_id in self._session.pending.items()
                if call_id in awaiting
            }
            self._session.pending_names = {
                call.call_id: call.name for call in outcome.pending
            }

            for call in outcome.pending:
                if call.call_id not in self._session.pending.values():
                    self._session.pending[self._session.next_number] = call.call_id
                    self._session.next_number += 1

            entries = [
                (number, self._session.pending_names[call_id])
                for number, call_id in sorted(self._session.pending.items())
            ]

        return _approval_listing(entries)

    def _reply(self, text: str) -> None:
        """Send a reply through the outbound path of the channel itself."""
        if not text:
            return

        for part in split_for_telegram(text):
            result = self._host.submit(
                ChannelActionRequest(
                    channel=self._settings.name,
                    action=ChannelAction.send_text,
                    target=self._settings.chat_id,
                    text=part,
                    origin=INBOUND_ORIGIN,
                )
            )

            if not result.accepted:
                logger.warning(
                    "An inbound reply of channel %s was rejected: %s",
                    self._settings.name,
                    result.reason,
                )
