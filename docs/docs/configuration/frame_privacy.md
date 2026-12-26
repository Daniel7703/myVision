---
id: frame_privacy
title: Frame privacy transform
---

The frame privacy transform anonymizes the pictures this system sends out. It is off by default, and it never changes the pixels that motion detection, object detection and recordings use unless you turn an extension switch on.

## What is transformed

A camera can select any of these output surfaces:

| Surface | What it covers |
| --- | --- |
| `preview` | The live preview and the single frame endpoints (`latest.jpg`, the image stream and the grid snapshot) |
| `export` | Export clips and the export thumbnail |
| `share` | The clips this system shares, which are the export clips |
| `vision_model_input` | The images handed to a vision model (review descriptions, object descriptions, live monitoring and chat) |

A surface that is not selected behaves exactly as it does today. A `surfaces` mapping lists exactly the surfaces that are in scope, so a surface it leaves out is not transformed. When no `surfaces` mapping is set, every output surface is in scope.

Two extension switches are separate and both default to off:

- `extend_to_recording` also transforms media recorded after the switch is turned on. Recordings that already exist are never rewritten.
- `extend_to_detection` also transforms the frames handed to motion and object detection. This changes what the detector sees, and the status shows that detection input is transformed.

Enabling an output surface never implies either switch.

## Surfaces that cannot be transformed

Some output paths do not pass through in-process frame processing, so no transform can be applied to them:

- The go2rtc restream of a camera that configures `live.streams`.
- A share link, which delivers a link to the recording player that is served from recordings.

The status marks these components as untransformable, and neither the status nor the settings page claims they are transformed.

The following output paths are not a component of any surface and never pass the transform stage either. The status endpoint lists them in `untransformable_paths`, and the global Frame privacy page lists them below its configuration form:

| Path | Why it cannot be transformed |
| --- | --- |
| `birdseye_latest_frame` | The birdseye frame is composed in the output process from the raw camera frames. |
| `preview_recorder` | The low frame rate preview recorder writes its own still frames and encodes the preview clips from them. |
| `event_thumbnail` | The event thumbnail is made from the frame cached for the tracked object and stored with the event. |
| `review_thumbnail` | The review thumbnail is written to disk by the review maintainer and served from stored media. |
| `recordings_snapshot` | The snapshot is extracted from a stored recording file, so the endpoint itself applies nothing. |

A recording that `extend_to_recording` transforms already holds transformed pixels, so a snapshot of it shows them; the snapshot path itself still applies no transform.

## Transform kinds

The built-in kinds are `blur`, `pixelize` and `silhouette`. None of them loads an extra model. `depth_map` is a registered optional kind with no implementation in this release: configuring it falls back to the untransformed picture, reports the reason, and is never replaced by another kind.

## Regions

`regions.mode` decides what is transformed:

- `full_frame` (default) transforms every pixel of the frame.
- `detections` transforms only the regions the detections of the same frame give, which are the tracked object boxes and their attribute boxes, such as faces and license plates. A region from an earlier frame is never applied to the current frame.

Region mode depends on detection results, so a target that was not detected is not transformed. `regions.categories` selects the labels whose boxes become regions, and `regions.padding` grows every box by a number of pixels. Boxes are clipped to the frame and degenerate boxes are dropped.

When the current frame has no region, `regions.no_region_fallback` decides:

- `full_frame` (default) transforms the whole frame instead.
- `untransformed` sends the untransformed frame and reports the surface as not transformed.

An export or a recording has no per frame detections, so a region mode always takes the fallback there.

## Frame rate cap

`max_fps` caps the transform frame rate of a camera. A continuous surface reuses the most recent transformed result instead of recomputing it, so an untransformed picture is never sent because of the cap. A single frame that was asked for is always transformed. The status reports the actual transform frame rate and the number of reused and skipped frames. The cap never changes the detection frame rate or the recording.

## Failure

A failed transform returns the untransformed picture, records the reason and marks that surface as not transformed. The current frame is not retried, and preview, recording, detection and notifications stay available. An image that could not be transformed is never handed to a vision model, so untransformed pixels do not leave the system.

## Configuration

The section can be set globally and per camera. An explicit camera setting wins over the global default, and an explicit `enabled: false` on a camera turns the transform off for that camera even when the global default enables it.

```yaml
frame_privacy:
  enabled: true
  kind: blur
  params:
    strength: 8
  max_fps: 10
  surfaces:
    preview: true
    export: true
    share: true
    vision_model_input: true
  extend_to_recording: false
  extend_to_detection: false
  regions:
    mode: full_frame
    categories: [person, face, license_plate]
    padding: 0
    no_region_fallback: full_frame

cameras:
  front_door:
    frame_privacy:
      enabled: false
```

A camera `params` section replaces the global `params` section as a whole, it is never merged key by key. A camera `surfaces` mapping replaces the global mapping the same way, so a surface only the global mapping lists is not in scope for that camera.

Validation is strict: an out of range value, a parameter the selected kind does not declare, an unknown field, an unknown transform kind or a wrong type is rejected when the configuration is loaded. The error names the camera, the field and the allowed range, and the whole section of that camera is rejected so a partly valid section never takes effect.

## Settings pages

Frame privacy has a page in each settings group, and both pages use the same section form as the other configuration pages:

- **Global configuration, Frame privacy** edits the global default and marks the cameras that override one of its fields.
- **Camera configuration, Frame privacy** edits one camera and shows its effective values, which are the camera's own settings filled in with the global default and then the built-in default.

The transform kinds and the parameters of each kind come from the runtime registry, so a kind this deployment does not register is never offered.

On the camera page, a field whose value differs from the global default is marked as overriding it, and the control next to the field restores it to the global default. A restored field follows the global default again as soon as the page is saved.

### What a save writes

- A camera save writes only the fields that differ from the global default. A field that was not changed and that the camera never set is not written, so it keeps following the global default.
- A field whose value equals the global default is not written either, so after the save it follows the global default again instead of staying pinned to the current global value.
- `params` and `surfaces` are replaced as a whole, so a save that changes one parameter or one surface writes the complete object the page showed.
- A global save writes only the changed fields, with the same whole-object rule for `params` and `surfaces`.
- Restoring every field of a camera removes the camera section.

A value that fails validation is rejected as a whole: the page shows the reason and no field of the section is written.

### Restart

The transform is built when the system starts, so a save never takes effect immediately. Every save asks for a restart and the page shows the restart hint. There is no hot update.

### Configuration profiles

Frame privacy does not support configuration profiles. Switching a profile does not resolve the section again, so the running transform keeps the settings it started with.

### Values reported by `/api/config`

`/api/config` reports `frame_privacy` as the effective values now: for a camera it is the camera's own settings filled in with the global default and the built-in default. The key set is unchanged, only the values changed from the raw merged fields to the effective ones. An external consumer that needs the raw values should read the configuration file.

## Status

Administrators can read the current state of every surface through the admin only `GET /frame_privacy` endpoint. Every surface reports one of:

- `applied`: the surface currently sends transformed pixels.
- `degraded`: the transform failed, and the status reports the reason.
- `untransformable`: the path cannot pass the transform stage.
- `pending`: no frame has been produced yet.
- `off`: the surface is not transformed.

The Frame privacy settings pages do not display per-camera status cards. The global page lists only the output paths that never pass the transform stage below its configuration form. The camera page does not show a status card for its camera.

While a restart is pending, the status endpoint reports the saved settings next to the settings the running transform uses, so the two are never confused.

The status endpoint also reports the effective kind, scope, parameters and frame rate cap, and whether each value came from the camera, the global default or the built-in default. Neither the endpoint nor the logs carry credentials or absolute host paths.
