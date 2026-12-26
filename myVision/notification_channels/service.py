"""Unified entry point for every channel action.

The notification pipeline and the admin entry point both submit the same
`ChannelActionRequest` here. This module applies the capability gate, resolves
and validates attachments, resolves message references, checks channel
availability and hands the prepared action to the bounded per-channel worker.
A rejected action is recorded as a failed delivery with a readable reason and
never reaches a sender.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from myVision.const import BASE_DIR
from myVision.notification_channels.actions import (
    Attachment,
    ChannelAction,
    ChannelActionRequest,
    ChannelActionResult,
    DeliveryState,
)
from myVision.notification_channels.attachments import (
    AttachmentResolver,
    build_attachment,
    check_attachment,
)
from myVision.notification_channels.delivery import (
    DEFAULT_HISTORY_SIZE,
    ChannelWorker,
    DeliveryIds,
    DeliveryRecord,
    delivery_status,
)
from myVision.notification_channels.errors import (
    AttachmentError,
    ChannelSendError,
    MessageReferenceError,
)
from myVision.notification_channels.inbound import (
    InboundSettings,
    TelegramInboundReceiver,
    build_inbound_settings,
)
from myVision.notification_channels.kinds import register_first_batch_kinds
from myVision.notification_channels.redaction import (
    CredentialRedactingFilter,
    CredentialRedactor,
    install_log_redaction,
    remove_log_redaction,
)
from myVision.notification_channels.references import MessageReferenceCache
from myVision.notification_channels.registry import (
    ChannelKind,
    get_kind,
    known_kind_names,
    list_kinds,
    missing_component_reason,
    missing_required_credentials,
    unsupported_action_reason,
)
from myVision.notification_channels.senders import (
    ChannelSender,
    OutgoingAction,
    SenderFactory,
    SessionFactory,
    default_sender_factory,
    default_session_factory,
)

logger = logging.getLogger(__name__)


@dataclass
class InboundState:
    """What the inbound receiver of one channel last reported.

    Attributes:
        running: Whether the inbound receiver of the channel is running.
        last_error: Last readable reason the receiver failed, None when the
            last attempt succeeded or none was made.
    """

    running: bool = False
    last_error: str | None = None


@dataclass
class ChannelRuntime:
    """Everything the channel layer holds for one configured channel.

    Attributes:
        name: Name of the channel instance.
        kind_name: Kind the configuration names.
        kind: Registered kind, or None when the kind is unknown.
        enabled: Whether the configuration enables the channel.
        available: Whether the channel can send right now.
        unavailable_reason: Readable reason when the channel cannot send.
        max_attempts: Largest number of send attempts for one delivery.
        queue_size: Largest number of pending deliveries.
        retry_backoff_seconds: Wait before the second attempt.
        max_backoff_seconds: Upper bound for the wait between attempts.
        reference_cache: Cache of sent message references.
        redactor: Redactor for reasons and log records of this channel.
        history: Bounded record history of this channel.
        worker: Worker of an available channel, None otherwise.
        sender: Sender of an available channel, None otherwise.
        inbound_enabled: Whether the configuration enables inbound commands
            for a kind that supports them.
        inbound_settings: What the inbound receiver of the channel needs to
            poll, None when the channel cannot receive commands.
    """

    name: str
    kind_name: str
    kind: ChannelKind | None
    enabled: bool
    available: bool
    unavailable_reason: str | None
    max_attempts: int
    queue_size: int
    retry_backoff_seconds: float
    max_backoff_seconds: float
    reference_cache: MessageReferenceCache
    redactor: CredentialRedactor
    history: deque[DeliveryRecord] = field(default_factory=deque)
    worker: ChannelWorker | None = None
    sender: ChannelSender | None = None
    inbound_enabled: bool = False
    inbound_settings: InboundSettings | None = None


class ChannelService:
    """Applies every gate and routes actions to the per-channel workers."""

    def __init__(
        self,
        config: Any,
        *,
        sender_factory: SenderFactory = default_sender_factory,
        attachment_resolver: AttachmentResolver | None = None,
        base_dir: str = BASE_DIR,
        history_size: int = DEFAULT_HISTORY_SIZE,
        start_workers: bool = True,
        inbound_session_factory: SessionFactory = default_session_factory,
    ) -> None:
        """Build the channel layer for a configuration.

        Args:
            config: The running Frigate config.
            sender_factory: Builds the sender of a channel kind. Injectable for
                tests.
            attachment_resolver: Resolves attachment requests. Injectable for
                tests.
            base_dir: Media root the existing media artifacts live under.
            history_size: Number of delivery records kept per channel.
            start_workers: Whether the worker threads start right away.
            inbound_session_factory: Builds the HTTP session an inbound receiver
                polls with. Injectable for tests.
        """
        register_first_batch_kinds()

        self._config = config
        self._sender_factory = sender_factory
        self._attachment_resolver = attachment_resolver or AttachmentResolver(
            config, base_dir=base_dir
        )
        self._history_size = history_size
        self._delivery_ids = DeliveryIds()
        self._channels: dict[str, ChannelRuntime] = {}
        self._inbound_states: dict[str, InboundState] = {}
        self._inbound_session_factory = inbound_session_factory
        self._receivers: dict[str, TelegramInboundReceiver] = {}
        self._log_filters: list[tuple[logging.Logger, CredentialRedactingFilter]] = []

        section = getattr(config, "notification_channels", None)
        channels = getattr(section, "channels", None) or {}

        for name, channel in channels.items():
            self._channels[name] = self._build_runtime(name, channel, start_workers)
            self._inbound_states[name] = InboundState()

        combined = CredentialRedactor()
        for runtime in self._channels.values():
            for value in self._credential_values(runtime.name):
                combined.add(value)

        self._log_filters = install_log_redaction(combined)

    @property
    def channel_names(self) -> tuple[str, ...]:
        """Names of every configured channel instance."""
        return tuple(sorted(self._channels))

    def start(self) -> None:
        """Start the worker thread of every available channel."""
        for runtime in self._channels.values():
            if runtime.worker is not None:
                runtime.worker.start()

        self._start_inbound_receivers()

    def stop(self) -> None:
        """Stop every worker and release the channel layer."""
        for receiver in self._receivers.values():
            receiver.stop()

        self._receivers.clear()

        for runtime in self._channels.values():
            if runtime.worker is not None:
                runtime.worker.stop()

        remove_log_redaction(self._log_filters)
        self._log_filters = []

    def _start_inbound_receivers(self) -> None:
        """Start the inbound receiver of every channel that enables inbound."""
        for runtime in self._channels.values():
            settings = runtime.inbound_settings

            if (
                not runtime.inbound_enabled
                or settings is None
                or not runtime.available
                or runtime.name in self._receivers
            ):
                continue

            receiver = TelegramInboundReceiver(
                settings,
                self,
                session_factory=self._inbound_session_factory,
            )
            self._receivers[runtime.name] = receiver
            receiver.start()

    def wait_idle(self, timeout: float) -> bool:
        """Wait until no channel has a pending delivery.

        Args:
            timeout: Longest time to wait per channel in seconds.

        Returns:
            Whether every channel became idle within the timeout.
        """
        idle = True

        for runtime in self._channels.values():
            if runtime.worker is not None and not runtime.worker.wait_idle(timeout):
                idle = False

        return idle

    def kinds(self) -> list[dict[str, Any]]:
        """Return what every registered channel kind declares."""
        return [kind.as_dict() for kind in list_kinds()]

    def report_inbound_running(self, name: str, running: bool) -> None:
        """Record whether the inbound receiver of a channel is running.

        Args:
            name: Name of the channel instance.
            running: Whether the receiver is running right now.
        """
        state = self._inbound_states.get(name)

        if state is None:
            logger.debug("Ignoring inbound state of unknown channel %s", name)
            return

        state.running = running

    def report_inbound_error(self, name: str, reason: str | None) -> None:
        """Record the last readable inbound error of a channel.

        Args:
            name: Name of the channel instance.
            reason: Readable reason the receiver failed, None when the last
                attempt succeeded. Known credential values are replaced before
                the reason is stored.
        """
        runtime = self._channels.get(name)
        state = self._inbound_states.get(name)

        if runtime is None or state is None:
            logger.debug("Ignoring inbound error of unknown channel %s", name)
            return

        state.last_error = runtime.redactor.scrub_reason(reason)

    def status(self) -> dict[str, dict[str, Any]]:
        """Return the readable status of every configured channel."""
        return {
            name: self._channel_status(runtime)
            for name, runtime in sorted(self._channels.items())
        }

    def submit(
        self, request: ChannelActionRequest, *, role: str | None = None
    ) -> ChannelActionResult:
        """Submit one action for one channel.

        Args:
            request: The action, described by the unified action contract.
            role: Role the action is submitted for. None is the notification
                pipeline, which acts as the system principal.

        Returns:
            The result of the submission. A rejected action carries a readable
            reason and no send is attempted. This entry point never raises, so
            a publisher is never blocked by the channel layer.
        """
        runtime = self._channels.get(request.channel)

        if runtime is None:
            defined = ", ".join(self.channel_names) or "none"
            reason = (
                f"unknown channel '{request.channel}'; configured channels: {defined}"
            )
            logger.warning("Rejected channel action: %s", reason)
            return ChannelActionResult(
                accepted=False, state=DeliveryState.failed, reason=reason
            )

        try:
            return self._submit_to(runtime, request, role)
        except Exception as err:
            # a background-facing entry point: an unexpected error must not
            # reach the publisher and must not leak a credential
            return self._reject(
                runtime,
                request,
                f"unexpected channel error: {type(err).__name__}",
            )

    def _credential_values(self, name: str) -> list[object]:
        section = getattr(self._config, "notification_channels", None)
        channels = getattr(section, "channels", None) or {}
        channel = channels.get(name)
        credentials = getattr(channel, "credentials", None) or {}
        return list(credentials.values())

    def _build_runtime(
        self, name: str, channel: Any, start_workers: bool
    ) -> ChannelRuntime:
        credentials: Mapping[str, Any] = getattr(channel, "credentials", None) or {}
        kind = get_kind(channel.kind)
        inbound = getattr(channel, "inbound", None)
        runtime = ChannelRuntime(
            name=name,
            kind_name=channel.kind,
            kind=kind,
            enabled=bool(channel.enabled),
            available=False,
            unavailable_reason=None,
            max_attempts=int(channel.max_attempts),
            queue_size=int(channel.queue_size),
            retry_backoff_seconds=float(channel.retry_backoff_seconds),
            max_backoff_seconds=float(channel.max_backoff_seconds),
            reference_cache=MessageReferenceCache(int(channel.reference_cache_size)),
            redactor=CredentialRedactor(credentials.values()),
            history=deque(maxlen=self._history_size),
            inbound_enabled=bool(getattr(inbound, "enabled", False))
            and kind is not None
            and kind.supports_inbound,
            inbound_settings=build_inbound_settings(name, credentials, inbound),
        )

        reason: str | None = None

        if kind is None:
            registered = ", ".join(known_kind_names()) or "none"
            reason = (
                f"channel '{name}' uses unknown kind '{channel.kind}'; registered "
                f"kinds: {registered}"
            )
        elif not runtime.enabled:
            reason = f"channel '{name}' is disabled in the configuration"
        else:
            component_reason = missing_component_reason(kind)

            if component_reason is not None:
                reason = f"channel '{name}' is unavailable: {component_reason}"
            else:
                missing = missing_required_credentials(kind, credentials)

                if missing:
                    fields = ", ".join(missing)
                    reason = (
                        f"channel '{name}' is unavailable: kind '{kind.name}' requires "
                        f"credential(s) that are not configured: {fields}"
                    )

        if reason is None and kind is not None:
            try:
                runtime.sender = self._sender_factory(kind, credentials)
            except ChannelSendError as err:
                reason = f"channel '{name}' could not be initialized: {err.reason}"
            except Exception as err:
                reason = (
                    f"channel '{name}' could not be initialized: unexpected error "
                    f"{type(err).__name__}"
                )

        if reason is not None or kind is None or runtime.sender is None:
            runtime.available = False
            runtime.unavailable_reason = reason
            return runtime

        runtime.worker = ChannelWorker(
            name,
            runtime.sender,
            max_attempts=runtime.max_attempts,
            queue_size=runtime.queue_size,
            retry_backoff_seconds=runtime.retry_backoff_seconds,
            max_backoff_seconds=runtime.max_backoff_seconds,
            reference_cache=runtime.reference_cache,
            redactor=runtime.redactor,
            history=runtime.history,
            delivery_ids=self._delivery_ids,
        )
        runtime.available = True

        if start_workers:
            runtime.worker.start()

        return runtime

    def _submit_to(
        self, runtime: ChannelRuntime, request: ChannelActionRequest, role: str | None
    ) -> ChannelActionResult:
        kind = runtime.kind
        worker = runtime.worker

        if not runtime.available or kind is None or worker is None:
            return self._reject(
                runtime,
                request,
                runtime.unavailable_reason
                or f"channel '{runtime.name}' is not available",
            )

        gate_reason = unsupported_action_reason(kind, request.action)

        if gate_reason is not None:
            return self._reject(runtime, request, gate_reason)

        reference = None

        if request.action in (ChannelAction.reply, ChannelAction.react):
            try:
                reference = runtime.reference_cache.resolve(
                    runtime.name, request.message_reference or ""
                )
            except MessageReferenceError as err:
                return self._reject(runtime, request, err.reason)

            if request.target and request.target != reference.target:
                return self._reject(
                    runtime,
                    request,
                    f"reply and react must use the destination of the referenced "
                    f"message ('{reference.target}'), not '{request.target}'",
                )

            if request.action is ChannelAction.react and not request.reaction:
                return self._reject(runtime, request, "react requires a reaction")
        elif request.message_reference:
            return self._reject(
                runtime,
                request,
                f"action '{request.action.value}' does not take a message reference",
            )

        if (
            request.action is not ChannelAction.react
            and request.target
            and reference is None
            and not kind.supports_target_override
        ):
            return self._reject(
                runtime,
                request,
                f"channel kind '{kind.name}' does not support a target override; the "
                "destination comes from the channel credentials",
            )

        attachment: Attachment | None = None

        if request.action is ChannelAction.send_attachment:
            attachment, rejection = self._resolve_attachment(runtime, request, role)

            if rejection is not None:
                return rejection
        elif request.attachment is not None or request.attachment_request is not None:
            return self._reject(
                runtime,
                request,
                f"action '{request.action.value}' does not take an attachment; use "
                "send_attachment to send one",
            )

        needs_content = request.action in (
            ChannelAction.send_text,
            ChannelAction.reply,
        )

        if needs_content and not request.text:
            return self._reject(
                runtime,
                request,
                f"action '{request.action.value}' requires text",
            )

        target = reference.target if reference is not None else request.target
        outgoing = OutgoingAction(
            action=request.action,
            target=target,
            text=request.text,
            attachment=attachment,
            reference=reference,
            reaction=request.reaction,
        )
        return worker.submit(request, outgoing)

    def _resolve_attachment(
        self, runtime: ChannelRuntime, request: ChannelActionRequest, role: str | None
    ) -> tuple[Attachment | None, ChannelActionResult | None]:
        """Return the validated attachment and the rejection, if any."""
        kind = runtime.kind

        if kind is None:
            return None, self._reject(
                runtime, request, f"channel '{runtime.name}' is not available"
            )

        if request.attachment is not None:
            try:
                return (
                    check_attachment(
                        request.attachment, kind.attachment_limits, kind.name
                    ),
                    None,
                )
            except AttachmentError as err:
                return None, self._reject(runtime, request, err.reason)

        if request.attachment_request is not None:
            try:
                artifact = self._attachment_resolver.resolve(
                    request.attachment_request, role=role
                )
                return (
                    build_attachment(artifact, kind.attachment_limits, kind.name),
                    None,
                )
            except AttachmentError as err:
                return None, self._reject(runtime, request, err.reason)

        return None, self._reject(
            runtime,
            request,
            "send_attachment requires an existing media artifact: a review "
            "thumbnail, an event thumbnail or a media uri",
        )

    def _reject(
        self, runtime: ChannelRuntime, request: ChannelActionRequest, reason: str
    ) -> ChannelActionResult:
        scrubbed = runtime.redactor.scrub(reason) or reason
        now = time.time()
        record = DeliveryRecord(
            delivery_id=self._delivery_ids.next(runtime.name),
            channel=runtime.name,
            action=request.action,
            state=DeliveryState.failed,
            reason=scrubbed,
            target=request.target,
            event_type=request.event_type,
            origin=request.origin,
            camera=request.camera,
            created_at=now,
            updated_at=now,
        )
        runtime.history.append(record)
        logger.warning(
            "Channel %s rejected %s: %s",
            runtime.name,
            request.action.value,
            scrubbed,
        )
        return ChannelActionResult(
            accepted=False,
            state=DeliveryState.failed,
            reason=scrubbed,
            delivery_id=record.delivery_id,
        )

    def _channel_status(self, runtime: ChannelRuntime) -> dict[str, Any]:
        kind = runtime.kind
        inbound_state = self._inbound_states.get(runtime.name, InboundState())
        status: dict[str, Any] = {
            "name": runtime.name,
            "kind": runtime.kind_name,
            "enabled": runtime.enabled,
            "available": runtime.available,
            "unavailable_reason": runtime.unavailable_reason,
            "supported_actions": (
                sorted(action.value for action in kind.actions) if kind else []
            ),
            "attachment_limits": (kind.attachment_limits.as_dict() if kind else None),
            "reference_cache_size": runtime.reference_cache.max_entries,
            "reference_cache_entries": runtime.reference_cache.size(runtime.name),
            "inbound": {
                "enabled": runtime.inbound_enabled,
                "running": inbound_state.running,
                "last_error": inbound_state.last_error,
            },
        }

        if runtime.worker is not None:
            status.update(runtime.worker.status())
        else:
            status.update(
                delivery_status(
                    runtime.history,
                    pending=0,
                    queue_size=runtime.queue_size,
                    max_attempts=runtime.max_attempts,
                    retry_backoff_seconds=runtime.retry_backoff_seconds,
                    max_backoff_seconds=runtime.max_backoff_seconds,
                )
            )

        return status
