---
id: notification_channels
title: Channels
---

import NavPath from "@site/src/components/NavPath";

# Channels

Channels deliver the notifications Frigate already produces to an instant messaging destination, such as a Telegram chat, a Discord channel or a webhook you host.

Channels are an addition to the existing [notifications](/configuration/notifications). They read the same notification events, they never replace Web Push or MQTT, and a configuration without a `notification_channels` section behaves exactly as before.

:::info

In the settings UI, channels are managed on the admin-only <NavPath path="Settings > Channels" /> page, which sits directly above the Notifications entry in the Settings menu. The page contains the channel status table, the channel kinds and the `notification_channels` form section.

:::

:::info

The first batch of channel kinds runs inside the Frigate process and uses the HTTPS client that ships with Frigate, so there is nothing to install.

:::

## Supported channel kinds

Every kind declares the actions it supports, the credentials it needs, the attachment limits it accepts, the runtime components it requires and whether it supports inbound commands.

| Kind | Actions | Credentials | Attachment limits | Inbound commands | Install |
| --- | --- | --- | --- | --- | --- |
| `telegram` | `send_text`, `send_attachment`, `reply`, `react` | `bot_token` (required), `chat_id` (required), `message_thread_id` (optional), `api_base_url` (optional) | 10 MiB, `jpg`, `jpeg`, `png`, `webp` | Supported | Nothing to install |
| `discord` | `send_text`, `send_attachment` | `webhook_url` (required) | 8 MiB, `jpg`, `jpeg`, `png`, `webp`, `gif` | Not supported | Nothing to install |
| `signed_webhook` | `send_text`, `send_attachment` | `url` (required), `secret` (required), `signature_header` (optional) | 10 MiB, `jpg`, `jpeg`, `png`, `webp`, `gif` | Not supported | Nothing to install |

`reply` and `react` are only available through the admin action entry, because a notification route has no message to reference. `telegram` is the only kind of the first batch that accepts a `target` override in a route.

### Kind templates

Every kind declares a creation template: the credential fields with their defaults and the delivery parameter defaults. In the settings UI an admin picks a kind first, and the channel form then applies that template, so no parameter key has to be added by hand:

- Credential fields that the admin has to fill in are marked as required, and a channel that is missing a required credential is marked unavailable with a readable reason.
- Sensitive credential fields are entered masked, and a saved value is never echoed back in plain text.
- A kind that is not registered, or whose declared runtime components are missing, cannot be selected and shows the reason.
- Switching a channel to another kind removes the credential keys the new kind does not declare.
- Kind names and credential field names are shown in the current language and fall back to English.

`GET /notification_channels/kinds` returns the template of every kind, including whether the kind supports inbound commands.

### Runtime components and degradation

A kind can declare runtime components it needs. The first batch declares only the HTTPS client that ships with Frigate. When a declared component is missing, that channel is marked unavailable with a readable reason, no delivery is attempted for it, and every other channel keeps working.

## Configuration

Channel instances are defined once at the top level, credentials included. Routing rules reference a channel by name.

In the settings UI, channels are configured on the admin-only <NavPath path="Settings > Channels" /> page. The page uses the standard settings layout with a page heading and description, a **Channel status** card whose table sits in a bordered scroll container, and the **Channel instances** configuration section as a separate area. The registered-kind capability section and the camera override badge are not shown. Each channel instance card shows its kind select in the card header next to the instance name. Routing, the per-channel delivery parameters and the inbound block of a channel live under **Advanced settings** of that page, which is collapsed by default. Saving uses the existing configuration write path and keeps the existing validation. Changes to channels and inbound settings require a restart before they take effect.

```yaml
notification_channels:
  channels:
    ops:
      kind: telegram
      credentials:
        bot_token: "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
        chat_id: "-1001234567890"
    chat:
      kind: discord
      credentials:
        webhook_url: "https://discord.com/api/webhooks/123456789/abcdefghijklmnop"
  routes:
    reviews:
      - channel: ops
      - channel: chat
        action: send_attachment
```

### Channel fields

| Field | Default | Description |
| --- | --- | --- |
| `kind` | required | Registered channel kind that implements this channel. |
| `enabled` | `true` | Whether the channel accepts deliveries. A disabled channel keeps its configuration and status but never sends. |
| `credentials` | empty | Credential fields declared by the kind. Names and types are validated against the declaration. |
| `inbound` | disabled | Inbound command settings of the channel, see [Inbound commands](#inbound-commands). |
| `max_attempts` | `3` | Largest number of send attempts for one delivery, including the first attempt. |
| `queue_size` | `32` | Largest number of pending deliveries for this channel. |
| `retry_backoff_seconds` | `2.0` | Seconds to wait before the second attempt. The wait doubles with every further attempt. |
| `max_backoff_seconds` | `60.0` | Upper bound in seconds for the wait between two attempts. |
| `reference_cache_size` | `100` | Number of sent message references kept in memory for `reply` and `react`. |

```yaml
notification_channels:
  channels:
    ops:
      kind: telegram
      credentials:
        bot_token: "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
        chat_id: "-1001234567890"
      max_attempts: 5
      queue_size: 64
      retry_backoff_seconds: 2
      max_backoff_seconds: 60
      reference_cache_size: 200
```

### Route rules

A rule selects one channel for one event type.

| Field | Default | Description |
| --- | --- | --- |
| `channel` | required | Name of a channel defined in `notification_channels.channels`. |
| `action` | `send_text` | Action the channel performs. A route can select `send_text` or `send_attachment`. |
| `target` | empty | Destination inside the channel, such as a chat id. Only kinds that declare target override support accept it. |

### Event types

A route can be written for these event types, which mirror the existing notification trigger points:

- `reviews`
- `triggers`
- `watchlist_hit`
- `camera_monitoring`
- `notification_test`

### Routing priority

Routes exist at two levels: the global `notification_channels.routes` and the per-camera `notification_routes`.

1. A camera rule list for an event type replaces the global rule list for that camera.
2. An empty camera list still replaces the global list, so that camera sends nothing for that event type.
3. An event type without a rule list selects no channel.
4. Only the selected channels receive content. A channel that no rule selects never receives anything.

```yaml
cameras:
  front_door:
    notification_routes:
      reviews:
        - channel: ops
      triggers: []
```

A configuration is rejected at startup, with a readable reason, when it references an unknown kind, an undeclared credential field, a credential of the wrong type, an unknown channel, an unknown event type, an action the kind does not declare or a camera channel selection that names an unknown channel.

### Per-camera channel selection

A camera can limit the channels it may use, independently of the routes. The selection lives in `cameras.<name>.notifications.channels` and is edited in the **Notification channels** column of **Global settings** on the notifications page:

```yaml
cameras:
  front_door:
    notifications:
      channels:
        - web_push
        - ops
```

- Values are channel names from `notification_channels.channels` plus the reserved name `web_push` for Web Push.
- An unset selection means the camera receives notifications on every enabled channel.
- A channel that is not in the selection never receives notifications from that camera, even when a route points at it. The same applies to Web Push: a camera whose selection excludes `web_push` gets no browser push.
- The selection and the routes apply together, so actual delivery is the intersection of both.
- Test notifications have no camera context, so they follow the global routing and ignore the camera selection.

### Which events reach a channel

A channel receives an event when the existing notification pre-gates allow it:

- the camera has notifications enabled
- notifications for that camera are not suspended
- the camera's channel selection contains the channel, or the camera has no selection
- for `triggers`, the trigger declares the `notification` action
- for `notification_test`, at least one camera has notifications enabled

Filters that belong to Web Push only, such as the alert severity requirement and the cooldown, are not applied to channels. Select the event types you want in the routes instead.

## Actions

Every channel exposes the same four actions through one entry point with one parameter structure:

| Action | Content | Notes |
| --- | --- | --- |
| `send_text` | text | The default action of a route. |
| `send_attachment` | text and one attachment | The attachment is validated against the kind limits before it is queued. |
| `reply` | text and a message reference | The reference must belong to a message this system sent on the same channel. |
| `react` | a reaction and a message reference | The reference must belong to a message this system sent on the same channel. |

An action a kind does not declare is rejected with a readable reason, and nothing is sent.

Message references are kept in memory per channel, bounded by `reference_cache_size`. The oldest reference is dropped once the cache is full, and an unknown, expired or cross-channel reference is rejected with a readable reason. References do not survive a restart.

## Attachments

Attachments reuse the media artifacts the existing notifications already use:

- the review thumbnail file of a review notification
- the event thumbnail of a trigger or tracked target notification

Raw video frames are never read. The artifact is read through the existing media access path, so the camera and role checks apply. The size and format are validated against the limits the kind declares before the delivery is queued. When an attachment cannot be produced, cannot pass access control or exceeds a limit, that delivery fails with a readable reason and no truncated, degraded or placeholder content is sent.

## Credentials

Credentials follow the existing redaction flow:

- An admin read of the configuration returns the redaction sentinel instead of a saved credential value.
- Saving a configuration that still holds the sentinel keeps the stored value.
- A non-admin read of the configuration removes the channel section entirely.
- Credentials never appear in logs, delivery reasons, channel status or API responses. A known credential value is replaced with a placeholder before a reason is returned.

## Inbound commands

A channel can receive commands and hand them to the chat agent, so an admin can act on Frigate from the messaging app. Inbound is off by default, and only a kind that declares inbound support can enable it, which today is `telegram`.

Inbound is enabled in the `inbound` block of the channel instance, under **Advanced settings** of the channels page, and requires:

- `inbound.enabled` set to `true`
- a non-empty `inbound.allowed_senders` sender allowlist
- the credentials the kind declares as required, which stay in `credentials`

```yaml
notification_channels:
  channels:
    ops:
      kind: telegram
      credentials:
        bot_token: "<bot-token>"
        chat_id: "<chat-id>"
      inbound:
        enabled: true
        allowed_senders:
          - "123456789"
```

| Field | Default | Description |
| --- | --- | --- |
| `inbound.enabled` | `false` | Whether a sender on the allowlist may drive the chat agent through this channel. Only a kind that declares inbound support can enable it. |
| `inbound.allowed_senders` | empty | Platform sender ids that may send commands to this channel. Every other sender is ignored. A numeric id may be written unquoted. |

The `inbound` block declares no credential field, so credentials stay in `credentials` and any other key inside the block is rejected.

A configuration that enables inbound without an allowlist, without the required credentials, or on a kind that does not support inbound is rejected with a readable reason. The inbound configuration never contains a credential value in plain text. Inbound changes take effect after a restart.

### Accepted messages

Only text messages from an allowlisted sender in the chat the channel is bound to (the channel's `chat_id`) are processed. Everything else is ignored silently:

- messages from senders that are not on the allowlist
- messages from allowlisted senders in another chat
- non-text messages

An ignored message never reaches the agent and never receives a reply. Logs never contain credentials or message text.

### Commands and the agent

An accepted text command is handed to the chat agent as a user message. The agent runs with full permissions, limited to the enabled cameras.

Each channel chat is bound to a fixed service identity and one persistent session:

- The session never appears in the web chat list, and other users cannot read, continue or delete it.
- Only one command per session runs at a time. A command that arrives while the previous one is still processing is answered that the previous command is still being processed.
- `/new` starts a new conversation for that channel chat, and the previous conversation is not carried over.

### Approving write tools in the channel

Full permissions do not skip approval: a write tool still has to be approved, and the approval happens in the channel.

- While a write tool call is pending, the channel lists the pending tool names with their numbers, and the run pauses.
- `/approve <number>` approves the call and resumes the same run.
- `/reject <number>` rejects the call and hands the rejection back to the agent.
- An invalid or expired number is answered with a readable reason and does not change any pending call.
- A new text command while a call is pending is handled as a new message, and the pending call is abandoned.

### Replies and failures

- The agent's reply is sent back to the same chat through the channel's own outbound path.
- A reply longer than the channel's single message limit is split into several messages, without losing content.
- When processing fails, the channel replies with a readable reason that never contains credentials, URLs or raw platform errors.

### Isolation

Inbound receiving is independent of outbound delivery. A failure, timeout or exception in inbound receiving never affects outbound delivery, detection or recording, and never blocks another channel. A channel without inbound keeps its existing outbound behavior and starts no inbound receiver.

## Delivery states and retries

Each enabled channel owns one bounded queue and one worker thread. Submitting a delivery only enqueues it and returns, so a slow or failing channel never blocks detection, recording, Web Push, MQTT or another channel.

| State | Meaning |
| --- | --- |
| `queued` | The delivery is waiting in the queue or is being sent for the first time. |
| `sent` | The platform accepted the delivery. The delivery carries a message reference. |
| `retrying` | An attempt failed and the delivery is waiting for its next attempt. |
| `failed` | The delivery was rejected or used up its attempts. It is not retried again. |

Retry rules:

- `max_attempts` counts the first attempt. With the default of `3`, a delivery is sent at most three times.
- The wait before the next attempt is `retry_backoff_seconds` multiplied by two for every attempt already made, capped at `max_backoff_seconds`.
- A retry never blocks the worker or the publisher. The delivery waits in a delayed set until its backoff expires.
- Once the attempts are used up, the delivery enters `failed` and keeps its readable reason.
- A delivery submitted while the queue is full is rejected with a readable reason and enters `failed`. The publisher is not blocked.

Delivery state lives in memory only. Nothing is persisted and nothing is replayed after a restart.

## Troubleshooting

Channel status is available to admins and reports, per channel:

| Key | Meaning |
| --- | --- |
| `available` | Whether the channel can send. |
| `unavailable_reason` | Why the channel cannot send, such as a missing credential, a missing runtime component or a disabled channel. |
| `pending` | Deliveries that are queued, waiting for a retry or in flight. |
| `queue_size` | Configured bound for `pending`. |
| `last_delivery` | The most recent delivery, with `state`, `attempts`, `reason` and `message_reference`. |
| `recent_deliveries` | The most recent deliveries of the channel. |

Every channel status also carries an `inbound` block, admin only like the rest of the status:

| Key | Meaning |
| --- | --- |
| `inbound.enabled` | Whether the configuration enables inbound commands for this channel. |
| `inbound.running` | Whether the inbound receiver of the channel is running. |
| `inbound.last_error` | The last readable reason the receiver failed, or `null` when the last attempt succeeded or none was made. |

Common observations:

| Observation | Cause |
| --- | --- |
| `available` is `false` and `unavailable_reason` names a credential field | A required credential is not configured. |
| `available` is `false` and `unavailable_reason` names a runtime component | A component the kind declares is missing. |
| `last_delivery.state` is `failed` with "queue is full" | The channel is slower than the event rate. Raise `queue_size` or lower the event rate. |
| `last_delivery.state` is `failed` after `max_attempts` attempts | The platform rejected every attempt. Read `last_delivery.reason`. |
| `last_delivery.state` stays `retrying` | The channel is waiting for its backoff. Lower `retry_backoff_seconds` or `max_backoff_seconds` to shorten the wait. |
| No delivery is recorded for an event type | No rule selects a channel for that event type, a camera rule replaced the global rule, or the camera's channel selection excludes the channel. |

## Admin API

Channel kinds, channel status and the action entry point are admin-only. A request without the admin role is rejected.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/notification_channels/kinds` | What every registered kind declares: actions, credential fields with their defaults, delivery parameter defaults, platform requirements, failure semantics, attachment limits and whether the kind supports inbound commands. |
| `GET` | `/notification_channels/status` | Per channel: availability, unavailable reason, queue state, recent deliveries and the inbound block (`inbound.enabled`, `inbound.running`, `inbound.last_error`). |
| `POST` | `/notification_channels/action` | Submit one action to one channel. |

The action entry point is the only way to use `reply` and `react`. It accepts the unified action contract:

```json
{
  "channel": "ops",
  "action": "send_text",
  "target": "",
  "text": "hello",
  "attachment": null,
  "message_reference": null,
  "reaction": ""
}
```

An attachment names an existing media artifact:

```json
{
  "kind": "review_path",
  "camera": "front_door",
  "review_thumb_path": "/media/clips/review/thumb-front_door-review-1.webp"
}
```

Supported attachment sources are `review_path`, `review`, `event` and `uri`.

The action is only queued, so the response describes the submission:

```json
{
  "success": true,
  "accepted": true,
  "state": "queued",
  "reason": null,
  "delivery_id": "ops-1",
  "attempts": 0,
  "message_reference": null
}
```

A rejected action answers with status `400`, a readable `reason` and no send attempt. No response of these endpoints contains a credential.
