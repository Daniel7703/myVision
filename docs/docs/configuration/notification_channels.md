---
id: notification_channels
title: Notification Channels
---

# Notification Channels

Notification channels deliver the notifications Frigate already produces to an instant messaging destination, such as a Telegram chat, a Discord channel or a webhook you host.

Channels are an addition to the existing [notifications](/configuration/notifications). They read the same notification events, they never replace Web Push or MQTT, and a configuration without a `notification_channels` section behaves exactly as before.

:::info

The first batch of channel kinds runs inside the Frigate process and uses the HTTPS client that ships with Frigate, so there is nothing to install.

:::

## Supported channel kinds

Every kind declares the actions it supports, the credentials it needs, the attachment limits it accepts and the runtime components it requires.

| Kind | Actions | Credentials | Attachment limits | Install |
| --- | --- | --- | --- | --- |
| `telegram` | `send_text`, `send_attachment`, `reply`, `react` | `bot_token` (required), `chat_id` (required), `message_thread_id` (optional), `api_base_url` (optional) | 10 MiB, `jpg`, `jpeg`, `png`, `webp` | Nothing to install |
| `discord` | `send_text`, `send_attachment` | `webhook_url` (required) | 8 MiB, `jpg`, `jpeg`, `png`, `webp`, `gif` | Nothing to install |
| `signed_webhook` | `send_text`, `send_attachment` | `url` (required), `secret` (required), `signature_header` (optional) | 10 MiB, `jpg`, `jpeg`, `png`, `webp`, `gif` | Nothing to install |

`reply` and `react` are only available through the admin action entry, because a notification route has no message to reference. `telegram` is the only kind of the first batch that accepts a `target` override in a route.

### Runtime components and degradation

A kind can declare runtime components it needs. The first batch declares only the HTTPS client that ships with Frigate. When a declared component is missing, that channel is marked unavailable with a readable reason, no delivery is attempted for it, and every other channel keeps working.

## Configuration

Channel instances are defined once at the top level, credentials included. Routing rules reference a channel by name.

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

A configuration is rejected at startup, with a readable reason, when it references an unknown kind, an undeclared credential field, a credential of the wrong type, an unknown channel, an unknown event type or an action the kind does not declare.

### Which events reach a channel

A channel receives an event when the existing notification pre-gates allow it:

- the camera has notifications enabled
- notifications for that camera are not suspended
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

Common observations:

| Observation | Cause |
| --- | --- |
| `available` is `false` and `unavailable_reason` names a credential field | A required credential is not configured. |
| `available` is `false` and `unavailable_reason` names a runtime component | A component the kind declares is missing. |
| `last_delivery.state` is `failed` with "queue is full" | The channel is slower than the event rate. Raise `queue_size` or lower the event rate. |
| `last_delivery.state` is `failed` after `max_attempts` attempts | The platform rejected every attempt. Read `last_delivery.reason`. |
| `last_delivery.state` stays `retrying` | The channel is waiting for its backoff. Lower `retry_backoff_seconds` or `max_backoff_seconds` to shorten the wait. |
| No delivery is recorded for an event type | No rule selects a channel for that event type, or a camera rule replaced the global rule. |

## Admin API

Channel kinds, channel status and the action entry point are admin-only. A request without the admin role is rejected.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/notification_channels/kinds` | What every registered kind declares: actions, credential fields, platform requirements, failure semantics and attachment limits. |
| `GET` | `/notification_channels/status` | Per channel: availability, unavailable reason, queue state and recent deliveries. |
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
