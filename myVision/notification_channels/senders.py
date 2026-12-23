"""Channel senders for the first batch of channel kinds.

Every sender uses the HTTPS client that already ships with Frigate, so the
first batch needs no additional installation. A sender never logs a credential
and never puts a credential, a request URL or a raw platform error into the
reason it raises: a request URL carries the Telegram bot token and is the
Discord webhook credential itself.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import requests

from myVision.notification_channels.actions import Attachment, ChannelAction
from myVision.notification_channels.errors import ChannelSendError
from myVision.notification_channels.references import MessageReference
from myVision.notification_channels.registry import ChannelKind

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 10

DEFAULT_TELEGRAM_BASE_URL = "https://api.telegram.org"
DEFAULT_SIGNATURE_HEADER = "X-Frigate-Signature"


@dataclass(frozen=True)
class OutgoingAction:
    """An action that passed every gate and is ready to be sent.

    Attributes:
        action: The action to perform.
        target: Destination inside the channel. Empty uses the channel default.
        text: Message text.
        attachment: Attachment bytes that passed the declared limits.
        reference: Message this system sent, for reply and react.
        reaction: Reaction to add, for react.
    """

    action: ChannelAction
    target: str
    text: str
    attachment: Attachment | None = None
    reference: MessageReference | None = None
    reaction: str = ""


@dataclass(frozen=True)
class SendOutcome:
    """What a platform reported for a successful action.

    Attributes:
        platform_message_id: Identifier the platform returned for the message,
            empty when the platform returns none.
        target: Destination the message was sent to.
    """

    platform_message_id: str
    target: str


class ChannelSender(Protocol):
    """A configured channel instance that can perform actions."""

    def perform(self, action: OutgoingAction) -> SendOutcome:
        """Perform one action and return what the platform reported.

        Raises:
            ChannelSendError: The action could not be performed.
        """
        ...


SessionFactory = Callable[[], requests.Session]
SenderFactory = Callable[[ChannelKind, Mapping[str, Any]], ChannelSender]


class _NoRedirectSession(requests.Session):
    """Session that never follows redirects.

    A redirect could otherwise forward a credential and a payload to a host the
    operator did not configure.
    """

    def request(self, *args: Any, **kwargs: Any) -> requests.Response:
        kwargs["allow_redirects"] = False
        return super().request(*args, **kwargs)


def default_session_factory() -> requests.Session:
    return _NoRedirectSession()


def _with_query(url: str, query: str) -> str:
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}{query}"


class _HTTPSender:
    """Shared request handling for the senders of the first batch."""

    def __init__(
        self,
        kind: ChannelKind,
        credentials: Mapping[str, Any],
        session_factory: SessionFactory = default_session_factory,
    ) -> None:
        self._kind = kind
        self._credentials = dict(credentials)
        self._session_factory = session_factory
        self._session: requests.Session | None = None

    def perform(self, action: OutgoingAction) -> SendOutcome:
        """Perform one action. Every sender of the first batch overrides this."""
        raise NotImplementedError

    def _text(self, name: str) -> str:
        value = self._credentials.get(name)
        return value if isinstance(value, str) else ""

    def _request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        if self._session is None:
            self._session = self._session_factory()

        try:
            return self._session.request(
                method, url, timeout=REQUEST_TIMEOUT_SECONDS, **kwargs
            )
        except requests.RequestException as err:
            # the exception text carries the request URL, which holds the
            # credential for two of the three kinds
            raise ChannelSendError(
                f"{self._kind.name} request failed: {type(err).__name__}"
            ) from None

    @staticmethod
    def _json_body(response: requests.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError:
            return {}

        return body if isinstance(body, dict) else {}

    def _failure(self, status_code: int, detail: str) -> ChannelSendError:
        permanent = self._kind.failure_semantics.is_permanent(status_code)
        reason = f"{self._kind.name} rejected the request with status {status_code}"

        if detail:
            reason = f"{reason}: {detail}"

        return ChannelSendError(reason, permanent=permanent)

    def close(self) -> None:
        """Release the session of this sender."""
        session, self._session = self._session, None

        if session is not None:
            session.close()


class TelegramSender(_HTTPSender):
    """Telegram Bot API sender."""

    def perform(self, action: OutgoingAction) -> SendOutcome:
        token = self._text("bot_token")
        base = (self._text("api_base_url") or DEFAULT_TELEGRAM_BASE_URL).rstrip("/")
        reference = action.reference
        target = (
            reference.target
            if reference is not None
            else (action.target or self._text("chat_id"))
        )
        data: dict[str, Any] = {"chat_id": target}
        files: dict[str, tuple[str, bytes, str]] | None = None
        thread_id = self._credentials.get("message_thread_id")

        if action.action is ChannelAction.send_text:
            method = "sendMessage"
            data["text"] = action.text
        elif action.action is ChannelAction.send_attachment:
            method = "sendPhoto"
            data["caption"] = action.text
            attachment = action.attachment

            if attachment is None:
                raise ChannelSendError(
                    "send_attachment requires an attachment", permanent=True
                )

            files = {
                "photo": (
                    attachment.filename,
                    attachment.data,
                    attachment.content_type,
                )
            }
        elif action.action is ChannelAction.reply:
            method = "sendMessage"
            data["text"] = action.text
            data["reply_to_message_id"] = _telegram_message_id(reference)
        elif action.action is ChannelAction.react:
            method = "setMessageReaction"
            data["message_id"] = _telegram_message_id(reference)
            data["reaction"] = [{"type": "emoji", "emoji": action.reaction}]
        else:
            raise ChannelSendError(
                f"channel kind '{self._kind.name}' does not support action "
                f"'{action.action.value}'",
                permanent=True,
            )

        if thread_id is not None and action.action is not ChannelAction.react:
            data["message_thread_id"] = thread_id

        response = self._request(
            "POST",
            f"{base}/bot{token}/{method}",
            data=data,
            files=files,
        )
        body = self._json_body(response)

        if response.status_code >= 400 or body.get("ok") is not True:
            description = body.get("description")
            raise self._failure(
                response.status_code,
                description if isinstance(description, str) else "",
            )

        if action.action is ChannelAction.react:
            return SendOutcome(
                platform_message_id=reference.platform_message_id if reference else "",
                target=target,
            )

        result = body.get("result")
        message_id = result.get("message_id") if isinstance(result, dict) else None
        return SendOutcome(
            platform_message_id=str(message_id) if message_id is not None else "",
            target=target,
        )


def _telegram_message_id(reference: MessageReference | None) -> int:
    if reference is None:
        raise ChannelSendError(
            "reply and react require a message reference", permanent=True
        )

    try:
        return int(reference.platform_message_id)
    except ValueError:
        raise ChannelSendError(
            "the stored message reference is not a Telegram message id",
            permanent=True,
        ) from None


class DiscordSender(_HTTPSender):
    """Discord incoming webhook sender."""

    def perform(self, action: OutgoingAction) -> SendOutcome:
        if action.action not in (
            ChannelAction.send_text,
            ChannelAction.send_attachment,
        ):
            raise ChannelSendError(
                f"channel kind '{self._kind.name}' does not support action "
                f"'{action.action.value}'",
                permanent=True,
            )

        endpoint = _with_query(self._text("webhook_url"), "wait=true")

        if action.action is ChannelAction.send_text:
            response = self._request("POST", endpoint, json={"content": action.text})
        else:
            attachment = action.attachment

            if attachment is None:
                raise ChannelSendError(
                    "send_attachment requires an attachment", permanent=True
                )

            response = self._request(
                "POST",
                endpoint,
                data={"payload_json": json.dumps({"content": action.text})},
                files={
                    "files[0]": (
                        attachment.filename,
                        attachment.data,
                        attachment.content_type,
                    )
                },
            )

        body = self._json_body(response)

        if response.status_code >= 400:
            message = body.get("message")
            raise self._failure(
                response.status_code, message if isinstance(message, str) else ""
            )

        message_id = body.get("id")
        return SendOutcome(
            platform_message_id=str(message_id) if message_id else "",
            target=action.target,
        )


class SignedWebhookSender(_HTTPSender):
    """Generic webhook sender that signs the request body with an HMAC."""

    def perform(self, action: OutgoingAction) -> SendOutcome:
        payload: dict[str, Any] = {
            "action": action.action.value,
            "target": action.target,
            "text": action.text,
        }

        if action.reaction:
            payload["reaction"] = action.reaction

        if action.reference is not None:
            payload["reference"] = {
                "platform_message_id": action.reference.platform_message_id,
                "target": action.reference.target,
            }

        if action.attachment is not None:
            payload["attachment"] = {
                "filename": action.attachment.filename,
                "content_type": action.attachment.content_type,
                "data": base64.b64encode(action.attachment.data).decode("ascii"),
            }

        body = json.dumps(payload, sort_keys=True).encode("utf-8")
        signature = hmac.new(
            self._text("secret").encode("utf-8"), body, hashlib.sha256
        ).hexdigest()
        header = self._text("signature_header") or DEFAULT_SIGNATURE_HEADER
        response = self._request(
            "POST",
            self._text("url"),
            data=body,
            headers={
                "Content-Type": "application/json",
                header: f"sha256={signature}",
            },
        )

        if response.status_code >= 400:
            raise self._failure(response.status_code, "")

        parsed = self._json_body(response)
        message_id = parsed.get("id") or parsed.get("message_id")
        return SendOutcome(
            platform_message_id=str(message_id) if message_id else "",
            target=action.target,
        )


_SENDER_CLASSES: dict[str, type[_HTTPSender]] = {
    "telegram": TelegramSender,
    "discord": DiscordSender,
    "signed_webhook": SignedWebhookSender,
}


def default_sender_factory(
    kind: ChannelKind, credentials: Mapping[str, Any]
) -> ChannelSender:
    """Build the sender of a channel kind.

    Args:
        kind: Kind the channel instance declares.
        credentials: Configured credential values of the channel instance.

    Returns:
        A sender for the kind.

    Raises:
        ChannelSendError: No sender is registered for the kind.
    """
    sender_class = _SENDER_CLASSES.get(kind.name)

    if sender_class is None:
        raise ChannelSendError(
            f"no sender is registered for channel kind '{kind.name}'",
            permanent=True,
        )

    return sender_class(kind, credentials)
