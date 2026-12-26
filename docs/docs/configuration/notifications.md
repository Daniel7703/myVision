---
id: notifications
title: Notifications
---

import ConfigTabs from "@site/src/components/ConfigTabs";
import TabItem from "@theme/TabItem";
import NavPath from "@site/src/components/NavPath";
import FaqItem from "@site/src/components/FaqItem";

# Notifications

Frigate offers native notifications using the [WebPush Protocol](https://web.dev/articles/push-notifications-web-push-protocol) which uses the [VAPID spec](https://tools.ietf.org/html/draft-thomson-webpush-vapid) to deliver notifications to web apps using encryption.

:::info

Push notifications require internet access from the Frigate server to the browser vendor's push service (e.g., Google FCM, Mozilla autopush). See [Network Requirements](/myVision/network_requirements#push-notifications) for details.

:::

## Setting up Notifications

In order to use notifications the following requirements must be met:

- Frigate must be accessed via a secure `https` connection while signed in as a Frigate user ([see the authorization docs](/configuration/authentication)).
- A supported browser must be used. Currently Chrome, Firefox, and Safari are known to be supported.
- In order for notifications to be usable externally, Frigate must be accessible externally.
- For iOS devices, some users have also indicated that the Notifications switch needs to be enabled in iOS Settings --> Apps --> Safari --> Advanced --> Features.

### Configuration

Enable notifications and fill out the required fields.

Optionally, change the default cooldown period for notifications. The cooldown can also be overridden at the camera level.

Notifications will be prevented if either:

- The global cooldown period hasn't elapsed since any camera's last notification
- The camera-specific cooldown period hasn't elapsed for the specific camera

#### Global notifications

<ConfigTabs>
<TabItem value="ui">

1. Navigate to <NavPath path="Settings > Notifications" />.
   - Set **Email** to your email address
   - Turn on the global notifications switch

   The notification settings on this page only write the global switch and the email. Per-camera switches are not on this page, they stay in the camera settings, see [Per-camera notifications](#per-camera-notifications).

</TabItem>
<TabItem value="yaml">

```yaml
notifications:
  enabled: True
  email: "johndoe@gmail.com"
  cooldown: 10 # wait 10 seconds before sending another notification from any camera
```

</TabItem>
</ConfigTabs>

#### Per-camera notifications

<ConfigTabs>
<TabItem value="ui">

1. Navigate to <NavPath path="Settings > Camera configuration > Notifications" /> and select the desired camera.
   - Set **Enable notifications** to on
   - Set **Cooldown period** to the desired number of seconds to wait before sending another notification from this camera (e.g. `30`)

</TabItem>
<TabItem value="yaml">

```yaml
cameras:
  doorbell:
    ...
    notifications:
      enabled: True
      cooldown: 30 # wait 30 seconds before sending another notification from the doorbell camera
```

</TabItem>
</ConfigTabs>

### Registration

Once notifications are enabled, press the `Register This Device` button on the **Web Push settings** card on all devices that you would like to receive notifications on. This will register the background worker. After this Frigate must be restarted and then notifications will begin to be sent.

:::warning

Each registration is attached to the Frigate user account you are signed in as, so you must register over a secure connection to the authenticated port (`8971`). Reverse proxies and tunnels should point at port `8971`.

:::

## The notifications and channels pages

The Settings menu has a **Channels** entry directly above **Notifications**. The **Channels** page is visible to admins only; a non-admin user sees no channels entry and is redirected away from the page.

The **Notifications** page contains these areas, in this order:

1. **Notification settings**: the global enable switch and the notification email. Per-camera enable switches are not here, they stay in <NavPath path="Settings > Camera configuration > Notifications" />.
2. **Web Push settings**: device registration and the **Send test** button, which sits on the right side of the card. Registering, unregistering and sending a test notification work exactly as before.
3. **Global settings**: one row per camera with its effective notification state (read only) and a **Notification channels** multi-select column.

The **Channels** page contains the channel status table and the `notification_channels` configuration. Routing, the per-channel delivery parameters and the inbound block of a channel live under **Advanced settings** of that page, collapsed by default.

Each page has its own single page-level save entry. Saving the notifications page writes only the notification settings; saving the channels page writes only the channel configuration. A save that fails validation keeps the previous configuration and shows a readable reason. Changes to channels and inbound settings require a restart before they take effect.

See [Channels](/configuration/notification_channels) for channel kinds, credentials, routing, delivery and inbound commands.

### Choosing channels per camera

The **Notification channels** column of **Global settings** decides which channels a camera may use. Each camera shows a pill-shaped selector with the current selection; clicking it opens a popover with Web Push, every configured channel and **Select all**:

- A camera without a selection shows **All channels** on the pill, has every option selected in the popover and receives notifications on every enabled channel.
- A channel that is disabled or unavailable cannot be newly selected and shows the reason. A selection that was already saved stays in place and is marked unavailable, and that channel receives nothing for the camera.
- Saving writes only the cameras whose selection changed.

<ConfigTabs>
<TabItem value="ui">

1. Navigate to <NavPath path="Settings > Notifications" />.
   - In **Global settings**, open the **Notification channels** pill of the camera and select the channels it may use
   - Choose **Select all** to drop the selection and let the camera follow every enabled channel

</TabItem>
<TabItem value="yaml">

```yaml
cameras:
  doorbell:
    notifications:
      enabled: True
      channels:
        - web_push
        - ops
```

</TabItem>
</ConfigTabs>

The selection is stored in `cameras.<name>.notifications.channels` as a list of strings: `web_push` is the reserved name for Web Push, every other value is the name of a channel in `notification_channels.channels`. Leaving `cameras.<name>.notifications.channels` unset means all channels, and a selection that references an unknown channel name is rejected at startup with a readable reason.

Delivery is the intersection of the camera selection and the routing rules: the selection decides which channels are available to a camera, the routes decide which events go to which channel.

- A channel that the selection excludes never receives notifications from that camera, even when a route points at it. A camera whose selection excludes `web_push` gets no browser push.
- A camera whose notification switch is off, or whose notifications are suspended, receives nothing on any channel.
- Test notifications follow the global routing and ignore the camera selection.

## Supported Notifications

Currently notifications are only supported for review alerts. More notifications will be supported in the future.

Fast behavior triage can also send a notification when `review.genai.fast_triage.notify` is enabled for a camera. It only sends for review alerts whose fast triage result needs human review, reuses the existing notification channels and cooldowns, and does not create a new alert, change the review severity, or replace the normal full summary notification. Periodic retries for the same review do not send duplicate notifications. See [Fast Behavior Triage](/configuration/genai/genai_review#fast-behavior-triage) for details.

:::note

Currently, only Chrome supports images in notifications. Safari and Firefox will only show a title and message in the notification.

:::

## Reduce Notification Latency

Different platforms handle notifications differently, some settings changes may be required to get optimal notification delivery.

### Notification TTL

By default, Frigate sends notifications for an active alert with a `ttl` of `immediate`, so the push service either delivers them immediately or drops them. If your device is briefly unreachable (asleep, switching from Wi-Fi to cellular, or on a weak signal), those notifications are lost and you only receive the notification sent when the alert ends, which is always kept for up to an hour.

Setting `ttl` to `reliable` tells the push service to keep retrying these notifications for up to 30 seconds. This makes delivery more reliable, but a notification delivered late will still say an object is detected, even if the object has already left.

<ConfigTabs>
<TabItem value="ui">

1. Navigate to <NavPath path="Settings > Notifications" />.
   - Expand **Advanced Settings** in the notification settings and set **Notification TTL** to **Reliable**

</TabItem>
<TabItem value="yaml">

```yaml
notifications:
  ttl: reliable # retry an undelivered notification for up to 30 seconds
```

</TabItem>
</ConfigTabs>

### Android

Most Android phones have battery optimization settings. To get reliable Notification delivery the browser (Chrome, Firefox) should have battery optimizations disabled. If Frigate is running as a PWA then the Frigate app should have battery optimizations disabled as well.

## Notifications FAQ

<FaqItem id="how-do-i-debug-notifications-issues" question="How do I debug notifications issues?">

Push notifications involve Frigate, your browser, and your browser vendor's push service, so it helps to work from the server outward.

1. Enable debug logs for the push client by adding `myVision.comms.webpush: debug` to your `logger` configuration. Restart Frigate after this change.

   ```yaml
   logger:
     default: info
     logs:
       # highlight-next-line
       myVision.comms.webpush: debug
   ```

   These logs show exactly where a notification stopped, including:
   - `Email must be provided for push notifications to be sent` means the global `email` field is empty and nothing will ever be sent.
   - `Sending test notification` and `Sending push notification for <camera>, review ID <id>` mean Frigate handed the message off to the push service.
   - `Skipping notification for <camera> - in global cooldown period` (or `camera-specific cooldown period`) means your [cooldown](#configuration) values suppressed it.
   - `Notifications for <camera> are currently suspended` means notifications were suspended from <NavPath path="Settings > Notifications" /> or MQTT.
   - `Notification endpoint expired for <user>, received 410` means that device's subscription is no longer valid and it must be re-registered.
   - `Failed to send notification to <user> :: <status>` means the push service rejected the message. A `401` or `403` usually points at a VAPID or `email` problem, and a `5xx` is a problem on the push service's end.
   - If you see no messages at all when an alert occurs, the notification was never queued. Confirm an actual **alert** was created (notifications are not sent for detections), and that notifications are enabled both globally and for that camera.

2. Verify the basics that most reports come down to:
   - Frigate must be reached over `https` with a certificate your device trusts. Browsers silently refuse to register a service worker otherwise, and a self-signed certificate that is not installed as trusted on the device will fail.
   - On iOS, notifications only work when Frigate has been installed to the Home Screen via **Share > Add to Home Screen** and opened from that icon. Safari and Chrome tabs cannot receive web push on iOS.
   - Each device must be registered individually, and Frigate must be restarted after registering before anything can be sent, including test notifications.
   - The Frigate server needs outbound internet access to the browser vendor's push service. See [Network Requirements](/myVision/network_requirements#push-notifications).

3. Test from the UI. Use the `Send test` button on the **Web Push settings** card in <NavPath path="Settings > Notifications" />. If the log shows `Sending test notification` but nothing arrives on the device, the problem is between the push service and your device rather than in Frigate.

4. Check the browser side on the device that is not receiving notifications:
   - Confirm the site's notification permission is set to **Allow** in your browser or OS settings, and that a focus/do not disturb mode is not hiding them.
   - In desktop browsers, open Developer Tools > Application > Service Workers and confirm `notifications-worker.js` is registered and activated. Unregistering it and registering the device again will rebuild a broken subscription.
   - Check the browser console and your reverse proxy logs for failures loading `/notifications-worker.js` or errors on `/api/notifications/register`.

</FaqItem>

<FaqItem id="why-did-notifications-stop-arriving-after-working-for-a-while" question="Why did notifications stop arriving after working for a while?">

Push subscriptions are issued by the browser vendor and can be revoked, most often after a browser update, after clearing site data, or when a device has been offline for an extended period. When this happens the device still appears registered in Frigate, but the push service rejects the message. The debug logs will show `Notification endpoint expired` with a `404` or `410` status.

Unregister and re-register the affected device from <NavPath path="Settings > Notifications" />, then restart Frigate.

</FaqItem>

<FaqItem id="why-am-i-not-getting-notifications-for-one-specific-camera" question="Why am I not getting notifications for one specific camera?">

Work through these in order:

- Notifications are only sent for **alerts**. If the camera is producing detections instead, adjust the camera's `review > alerts > labels` so the objects you care about are classified as alerts.
- Confirm notifications are enabled for that camera in <NavPath path="Settings > Camera configuration > Notifications" />.
- If the camera has a channel selection in **Global settings** on the notifications page, a channel that is not selected never receives notifications from that camera. Test notifications ignore the selection, so a test that arrives does not prove the camera selection is correct.
- Check the camera's `cooldown` value, and remember that the global cooldown applies across all cameras. A busy camera can consume the global cooldown and suppress a quieter one.
- If [authentication](/configuration/authentication) is enabled with roles, users only receive notifications for the cameras their role grants access to.

</FaqItem>
