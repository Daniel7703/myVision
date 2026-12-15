---
id: phone_camera
title: Phone Camera
---

# Phone Camera

Frigate can accept a live stream from a phone browser and treat it as a regular
camera input. The phone publishes WebRTC media to go2rtc with WHIP, and Frigate
reads the resulting stream over RTSP for detection and recording.

This feature is designed for temporary or mobile camera positions. The phone
must keep the publishing page open in the foreground with the screen on.
Browsers stop camera capture when the page is hidden, locked, or moved to the
background, so continuous overnight or 24/7 monitoring is not supported.

## Requirements

- Frigate authentication must be enabled.
- Open Frigate over HTTPS. Camera access requires a secure browser context.
  A self-signed certificate is acceptable only for testing after the phone
  trusts it. The page never silently falls back to HTTP.
- The phone must reach the Frigate WebRTC port (8555 TCP and UDP by default).
  WebRTC needs a direct path to that port; expose it on the same network, over a
  VPN, or through a port forward. The publish page does not configure TURN.
- The browser must publish H.264 video. VP8 and VP9 only sessions are rejected
  because the rest of the Frigate pipeline expects H.264.

## Create a phone camera

An administrator creates the camera, its empty go2rtc stream, and a one-time
pairing code. The phone does not need a Frigate user account.

```bash
# Save an authenticated session cookie.
curl -c cookies.txt -X POST 'https://frigate.local:8971/api/login' \
  -H 'Content-Type: application/json' \
  -d '{"user":"admin","password":"YOUR_PASSWORD"}'

# Create the phone camera and print its pairing code.
curl -b cookies.txt -X POST 'https://frigate.local:8971/api/phone_camera' \
  -H 'Content-Type: application/json' \
  -d '{"name":"phone"}'
```

The response contains `pairing_code` and `pairing_expires_at`. The code is valid
for 10 minutes, can be used once, and is stored only as a hash. The nginx proxy
also rate limits the public pairing endpoint.

It also returns `pairing_url`, `pairing_url_status`, and
`pairing_url_options`. `pairing_url` is the complete link to open on the phone,
with the camera and code already filled in. Copy that link instead of rewriting
the host by hand.

The equivalent configuration is written automatically:

```yaml
go2rtc:
  streams:
    phone:

cameras:
  phone:
    enabled: true
    ffmpeg:
      inputs:
        - path: rtsp://127.0.0.1:8554/phone
          input_args: preset-rtsp-restream
          roles:
            - detect
            - record
    detect:
      enabled: true
      width: 1280
      height: 720
      fps: 10
    record:
      enabled: true
    live:
      streams:
        Stream 1: phone
```

The empty stream must be written as `phone:` (null). Do not write `phone: []`.
Frigate's go2rtc configuration generator keeps a null stream but drops an empty
list.

### Pairing address

The phone must be able to reach the address in the pairing link. Frigate chooses
that address in this order:

1. `phone_camera.public_url`, when configured.
2. The non-loopback host used to open the myVision UI.
3. A non-loopback network interface address on the myVision server.

Requests routed through the bundled nginx keep the browser's external host and
scheme in `X-Forwarded-Host` and `X-Forwarded-Proto`, so the generated link uses
the same address the administrator opened instead of the internal API port.
Set `public_url` when an outer proxy rewrites those headers or when the public
path differs from the internal one.

Loopback addresses such as `127.0.0.1` and `localhost` are never offered as
usable pairing links. `pairing_url_status` is `ready` when an HTTPS link is
available, `insecure` when only plain HTTP addresses are found, and
`unavailable` when no non-loopback address can be determined. A plain HTTP
address on a non-localhost host cannot capture camera video; configure HTTPS
before pairing the phone.

Interface candidates use the browser's actual port when the proxy exposes it
through `X-Forwarded-Host` or `Host`, except the API listener and the internal
UI port. Otherwise they use `networking.listen.external` (8971 by default).
Opening myVision through a loopback address therefore does not put the
internal API port in the link, and a non-default external port still produces a
reachable LAN link. When only an HTTP LAN address can be detected, the UI still
shows that address and pre-fills it in the manual base URL field, but Copy link
and Open pairing page stay disabled until an HTTPS address is supplied.

Set an explicit address when Frigate is behind a reverse proxy, uses a custom
domain, is reached through a port mapping, or is otherwise not safely
discoverable from the server's network interfaces:

```yaml
phone_camera:
  public_url: https://nvr.example.com:8971/
```

`public_url` may include a path prefix, for example
`https://example.com/myvision/`. It must be an absolute `http` or `https` URL
and must not include a query string or fragment. When multiple usable addresses
are found, `pairing_url_options` lists them and the UI lets the administrator
choose one.

## Pair the phone

Open the `pairing_url` from the response or from the pairing panel in the phone
browser. The page opens with the camera name and code already filled in, so the
administrator only needs to confirm the pairing.

To enter the values manually, open:

```text
https://frigate.local:8971/phone-camera.html
```

The page exchanges the pairing code for a device token and stores it in the
browser. The same exchange can be performed with curl:

```bash
curl -X POST 'https://frigate.local:8971/api/phone_camera/pair' \
  -H 'Content-Type: application/json' \
  -d '{"camera":"phone","code":"PAIRING_CODE"}'
```

The response contains a `device_token` valid for 7 days. Treat it as a secret.
It is not a Frigate user session and cannot be used to open the Frigate UI or
call management APIs.

The token is scoped to one camera and one stream. Use it only for WHIP
publishing:

```bash
curl -X POST 'https://frigate.local:8971/api/go2rtc/webrtc?dst=phone' \
  -H "X-Phone-Camera-Token: $DEVICE_TOKEN" \
  -H 'Content-Type: application/sdp' \
  --data-binary @offer.sdp
```

The publish request is accepted only when all of the following are true:

- the path is `/api/go2rtc/webrtc`
- the request has exactly one `dst` query parameter
- the token signature is valid and the token is not expired
- the token scope is `phone_publish`
- the token camera matches `dst`
- the token version matches the camera's current version

A successful request returns the SDP answer from go2rtc. The phone must then
keep the page visible and the screen on while it publishes.

## Manage the camera

List configured phone cameras:

```bash
curl -b cookies.txt 'https://frigate.local:8971/api/phone_camera'
```

Get one camera's status:

```bash
curl -b cookies.txt 'https://frigate.local:8971/api/phone_camera/phone'
```

Rotate the pairing code. If the camera was already paired, the old device token
is invalidated immediately:

```bash
curl -b cookies.txt -X POST 'https://frigate.local:8971/api/phone_camera/phone/pairing'
```

The same request also repairs a camera that lost its configuration after an
interrupted create, delete, or manual edit. If the camera entry is missing, the
API restores it. If the empty go2rtc stream is missing, the API recreates it and
restarts go2rtc. The camera's version and last publish time are preserved, and
the response contains a new pairing code. If the name is used by a non-phone
camera or a stream with a real source, the API returns 409 with
`code: phone_camera_conflict` and leaves the existing entry unchanged. If
writing, parsing, or restarting fails, the API restores the previous
configuration and returns 503 with `code: phone_camera_repair_failed`.

A camera entry with `configured: false` is missing its camera or stream config.
Use the repair request above from the UI, or delete the entry if it is no longer
needed.

Creating a camera also accepts an empty orphan go2rtc stream with the same name.
This lets a failed create be retried without first deleting the stream. A
camera entry or a stream with a real source still returns 409.

Revoke the current device token without deleting the camera:

```bash
curl -b cookies.txt -X POST 'https://frigate.local:8971/api/phone_camera/phone/revoke'
```

Revoking also restarts go2rtc to close an active WHIP session. Other go2rtc
streams reconnect after a brief interruption. If the restart fails, the API
returns 503, but the token version is already incremented, so the old token is
still invalid.

Delete the camera, its configuration, and its go2rtc stream:

```bash
curl -b cookies.txt -X DELETE 'https://frigate.local:8971/api/phone_camera/phone'
```

## Troubleshooting

- The page reports that camera access is unavailable: open Frigate over HTTPS
  and allow camera permission for the site.
- Pairing fails: the code may be expired, already used, or for a different
  camera name. Create a new pairing code.
- The camera list shows a configuration warning: use the repair action or the
  pairing request above. The API restores a missing camera or empty stream
  without requiring the state file to be deleted.
- Repair returns `phone_camera_conflict`: the name is already used by a
  non-phone camera or a stream with a real source. Rename the phone camera or
  remove the conflicting entry before repairing.
- Repair returns `phone_camera_repair_failed`: the previous configuration was
  restored. Check that the config file is writable and that go2rtc can restart,
  then retry the same request.
- Creating a camera reports a conflict after an interrupted attempt: retry with
  the same name. An empty orphan stream is reused, and a non-empty stream or a
  real camera with that name still needs to be renamed or removed first.
- The phone connects but Frigate shows no video: confirm that the browser
  negotiated H.264 and that UDP and TCP port 8555 are reachable from the phone.
- Video stops when the phone locks or the browser goes to the background: this
  is expected. Return to the page and tap Start publishing again.
