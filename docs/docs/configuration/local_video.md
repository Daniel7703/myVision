---
id: local_video
title: Local Video Sources
---

import NavPath from "@site/src/components/NavPath";

Frigate can use a video file or a directory of video files stored on the
Frigate server as a camera source. A single file loops with a 5 second pause
between playbacks. A directory plays its supported video files in natural
filename order, with a 5 second black pause after every file, including before
the directory loops back to the first file. This is useful for demos,
development, and reproducible test setups. It is not a replacement for a real
camera when current footage matters.

The Add Camera wizard can create this setup for you. An administrator selects
an existing file or first-level directory from the media library, and Frigate
writes a camera configuration plus a same-name go2rtc stream when no stream with
that name exists. The generated stream keeps the video and audio tracks and
feeds live view, audio detection, and live transcription from the same loop
playlist. An existing same-name go2rtc stream is reused without being
overwritten.

## Requirements

- The `admin` role is required. Viewer accounts cannot list, probe, or create
  local video cameras.
- A file source must be in the first level of the Frigate media root,
  `/media/frigate` inside the container.
- A directory source must be a first-level subdirectory of `/media/frigate`.
  Frigate reads only the first level of that directory and does not recurse.
  Hidden directories and symbolic links are rejected.
- A directory source must contain at least one supported video file. Empty or
  unreadable supported videos in a selected directory reject the directory
  with an error instead of being skipped silently.
- A file source must be a regular file, not a symbolic link, and it must be
  readable by the Frigate process.
- Supported extensions are `.mp4`, `.m4v`, `.mkv`, `.mov`, `.avi`, `.webm`,
  `.ts`, `.mts`, and `.m2ts`. The extension does not guarantee that the codec
  can be decoded.
- Directory scanning ignores hidden files, symbolic links, subdirectories, and
  files with unsupported extensions.

In Docker, mount the host directory that contains your videos to
`/media/frigate`. For example:

```yaml
services:
  frigate:
    volumes:
      - /path/to/your/videos:/media/frigate
```

For a directory source, create a subdirectory directly under `/media/frigate`,
for example `/media/frigate/demo_clips`, and put the videos directly in it.
Frigate does not scan nested subdirectories.

Do not place source videos in the `clips`, `recordings`, or `exports`
subdirectories, and avoid selecting those managed directories as directory
sources. Frigate writes to them during normal recording and export operations,
so their contents change frequently and can be very large.

## Create a camera from a local video

1. Copy or move the video, or the directory of videos, into the media root on
   the Frigate host. File sources are used in place and are not copied into
   managed storage. Directory sources are read in place and transcoded into
   managed storage.
2. Open <NavPath path="Settings > Global configuration > Camera management" />
   and click **Add New Camera**.
3. Enter a camera name, then select **Local video** as the camera source.
4. Choose **Single file** or **Directory**. For a file, pick one file from the
   list. For a directory, pick a first-level directory. The wizard probes the
   selection and shows the resolution, frame rate, duration, codec, and whether
   it has audio. For a directory, it also shows the file count, total duration,
   and the playback order.
5. Click **Continue**, review the summary, then click **Save New Camera**.
   For a file, Frigate generates a 5 second gap clip that matches the source
   codec and writes a concat playlist. For a directory, Frigate transcodes each
   file to a common intermediate format, generates a 5 second gap, and writes a
   concat playlist in natural filename order. If the name is not already used by
   a go2rtc stream, Frigate also writes a same-name video-and-audio copy stream.
6. Restart Frigate to apply all camera settings. Live preview uses the generated
   go2rtc stream with audio support when available, and falls back to JSMpeg
   when no valid matching stream can be used. Detection, audio detection, and
   recording use the new configuration only after Frigate restarts.

## API behavior

The wizard uses dedicated endpoints for this workflow:

- `GET /api/local_videos` returns `videos` and `directories`. Each directory
  entry contains `name`, `path`, and `video_count`.
- `POST /api/local_videos/probe` accepts a `path` to a file or a first-level
  directory. A directory response includes the ordered file list, reference
  video parameters, and `total_duration`.
- `POST /api/local_videos/cameras` accepts a `path` to a file or a first-level
  directory. For a directory, it generates the intermediate files, manifest,
  gap, and playlist. The response includes `source_type` and, for directories,
  `file_count`.
- The response also reports `loop_gap_seconds: 5`, the generated playlist path,
  and `go2rtc_stream_reused` so clients know whether a same-name stream was
  reused or generated.
- `PUT /api/local_videos/cameras/{camera}/source` rebuilds the loop for a new
  source of the same type, refreshes detect dimensions, keeps the audio-only
  restream input, and updates the managed go2rtc stream. A user-defined
  same-name stream is preserved.
- `DELETE /api/cameras/{camera}` removes the managed loop directory and only
  removes the go2rtc stream generated for that camera. A user-defined stream
  with the same name is left in place.

The local video create and update endpoints write the camera and managed
go2rtc stream through the same validated config-write path as
`PUT /api/config/set`, so go2rtc source security checks still apply and failed
writes roll back the generated loop artifacts. All endpoints require the
`admin` role.

## Generated configuration

The wizard writes a camera that reads a generated concat playlist and an
audio-only input that reads the same camera's go2rtc restream. For a file named
`driveway.mp4` and a camera named `driveway_loop`, the result is equivalent to:

```yaml
go2rtc:
  streams:
    driveway_loop: ffmpeg:/config/.local_video_loop/driveway_loop/loop.ffconcat#video=copy#audio=copy

cameras:
  driveway_loop:
    enabled: true
    ffmpeg:
      inputs:
        - path: /config/.local_video_loop/driveway_loop/loop.ffconcat
          input_args: -f concat -safe 0 -re
          roles:
            - detect
            - record
        - path: rtsp://127.0.0.1:8554/driveway_loop
          input_args: preset-rtsp-restream
          roles:
            - audio
    detect:
      width: 1280
      height: 720
      fps: 5
    live:
      streams:
        Stream 1: driveway_loop
```

The generated go2rtc source uses only allowlisted `ffmpeg:` parameters
(`#video=copy#audio=copy`) so it passes the same source security filter as
streams added through the config API. The playlist is therefore written with
relative paths, which ffmpeg's default concat safety rules accept without
passing a custom `#input` argument through go2rtc.

For a single file, the generated playlist repeats a relative source symlink and
the 5 second gap:

```text
ffconcat version 1.0
file 'source.mp4'
file 'gap.mkv'
file 'source.mp4'
file 'gap.mkv'
```

For a directory source, the playlist alternates each transcoded intermediate
with the gap using relative paths:

```text
ffconcat version 1.0
file 'media/ab12-clip1.mkv'
file 'gap.mkv'
file 'media/cd34-clip2.mkv'
file 'gap.mkv'
```

The sequence is repeated enough times to cover about 7 days of playback, with
a cap of 100000 repetitions. When a required duration is unavailable, creation
uses 5000 repetitions. `-re` reads the playlist at the native frame rate. This
produces a 5 second pause between every playback without copying, moving, or
transcoding a single-file source.

Directory intermediates use H.264 video, `yuv420p`, and AAC audio at 48 kHz
with two channels in an MKV container. They are encoded with `libx264` at
preset `veryfast` and CRF 20, which keeps the output close to the source while
remaining practical for a server CPU. The first video in playback order
determines the target resolution and frame rate. The target is capped at
1920x1080 and 30 frames per second. Smaller videos are not upscaled, and
different aspect ratios are letterboxed with black bars. Source videos without
audio receive a silent audio track so every intermediate has the same stream
layout.

Directory transcoding runs synchronously when the camera is created. The first
save can therefore take from seconds to several minutes, depending on the total
duration of the directory and the available CPU. Later Frigate starts only
transcode new or changed files; unchanged files reuse their existing
intermediates.

The playlist is finite; after the final gap clip reaches EOF, the existing
camera watchdog restarts ffmpeg after `ffmpeg.retry_interval`. No
`-stream_loop` wrap-seek is used. The same input feeds detection, recording,
and live view. Recording uses your existing global and per-camera recording
settings; adding the `record` role does not change retention.

## Loop gap and generated files

For a single file, the gap clip is a 5 second black video with a silent audio
track when the source has audio. Frigate matches the source video codec and,
where practical, the resolution, frame rate, and pixel format. The audio codec,
sample rate, and channel layout are matched as well.

For a directory source, the gap clip is a 5 second black video with silent AAC
audio. It matches the transcoded intermediates, so every file can share it.

Generated files are stored under `/config/.local_video_loop/<camera>/`:

- `gap.mkv` is the 5 second gap clip.
- `loop.ffconcat` is the playlist that references the source or intermediates
  and the gap using relative paths.
- `source.<ext>` is a symbolic link to the single-file source, allowing the
  relative playlist to pass ffmpeg concat's default safety check while the
  original media file stays in place.
- `manifest.json` is written for directory sources and records the source
  directory, target parameters, and file fingerprints.
- `media/` contains the transcoded intermediate files for a directory source.

Frigate creates these files when the camera is created and removes them when
the camera is deleted, without following the source symlink or modifying source
videos and source directories. Failed creations clean up partial files. Replacing
a source rebuilds the playlist and updates the audio-only input and managed
go2rtc stream; if the config write fails, the previous loop, playlist, and
go2rtc stream are restored.

Directory rebuilds happen when Frigate starts, before camera processes start.
Frigate rescans the source directory, adds new files, removes deleted files, and
retranscodes changed files. Unchanged files reuse their existing intermediates
through the fingerprints recorded in `manifest.json`. If the directory is
missing, empty, or unreadable at startup, Frigate logs a warning and keeps the
last successfully generated playlist. A rebuild failure for one directory
camera is logged and does not prevent other cameras from starting.

Frigate does not watch the source directory while it is running. Added,
removed, or changed files take effect only after the next restart.

Transcoded intermediates use additional disk space. The amount is roughly the
total duration of the directory's videos at the H.264 target bitrate, not the
full 7 day playlist duration. Deleting the camera removes the intermediates.
Consider this space when selecting a large directory.

Loop gaps require a video codec that Frigate can encode with FFmpeg. Common
codecs such as H.264 and HEVC are supported for single-file sources. For a
directory source, Frigate must be able to decode every selected file and encode
H.264 and AAC. If a file cannot be decoded or transcoded, camera creation fails
with the file name instead of silently falling back to a seamless loop.

Existing single-file local video cameras are migrated when Frigate starts. The
migration runs before the configuration is loaded and only touches inputs whose
path is `/config/.local_video_loop/<camera>/loop.ffconcat` and whose
`input_args` still contain `-stream_loop`. It removes that flag and its value,
and expands the standard two-entry playlist to 5000 repetitions. Other inputs
and nonstandard playlists are left unchanged. If a managed playlist is missing
or cannot be expanded, the flag is still removed and a warning is logged.

The migration is idempotent. After the flag is removed the camera no longer
matches, so later starts do not expand the playlist again. Before any migration
Frigate writes `/config/backup_config.yaml`. To roll back, stop Frigate and
restore that file over `config.yml`. The expanded playlist also works with the
old flag, so restoring only the configuration is safe. Directory sources do not
use this migration; their playlist is rebuilt at startup.

Local video cameras created before go2rtc stream and audio-input generation are
not rewritten automatically at startup. Replacing the camera's source updates
the loop playlist, adds or refreshes the audio-only RTSP input, and writes the
managed go2rtc stream while preserving any user-defined stream with the same
name.

The `live.streams` entry gives Live a stream name. With the generated go2rtc
stream, Live can use MSE or WebRTC with audio support and the audio output
button is available; audio detection and live transcription consume the same
restream so their timing follows the live video. A same-name go2rtc stream that
already existed in your configuration is reused without being overwritten. If a
matching usable stream is absent, the frontend falls back to the built-in
JSMpeg player, which has no audio track.

## Detection sizing

Frigate derives detection dimensions from the probed video:

- The short side is scaled to at most 720 pixels.
- Smaller videos are not upscaled.
- Width and height are rounded down to even numbers.
- The detection frame rate defaults to 5 frames per second and can be set
  between 1 and 10 frames per second in the camera configuration.

For a directory source, the reference video is the first file in playback
order after the 1920x1080 and 30 frames per second cap. Detection dimensions
are derived from that reference.

You can change these values later in the camera configuration if needed.

## Codec and live view limits

Frigate can detect and record common codecs that FFmpeg supports, including
H.264 and HEVC. Browser live view is more restrictive:

- H.264 is the safest choice for live view in all supported browsers.
- Directory sources are transcoded to H.264 and AAC, so their generated
  playlist uses H.264 for detection, recording, and live view.
- HEVC/H.265 may not play in browsers that do not support it even through the
  generated go2rtc copy stream. If you need transcoding or a custom source,
  configure your own go2rtc stream with the same name before creating the
  camera. Frigate reuses that user-defined stream and does not overwrite or
  delete it.
- A file with no video stream, invalid dimensions, or a corrupt container is
  rejected before any configuration is written. For a directory source, the
  error names the failing file.
- Loop gap generation requires a codec that the bundled FFmpeg can encode. If
  a single-file source's video or audio codec cannot be matched, camera
  creation fails with an explanatory error.

Without a matching go2rtc stream, Live uses the built-in jsmpeg player. jsmpeg
is served directly by the Frigate output process and does not depend on go2rtc.
Its resolution and frame rate follow the camera output rather than the source
file, and it does not include audio. If jsmpeg is not sufficient, configure a
same-name go2rtc stream yourself and restart Frigate.

## Source file behavior

Frigate does not upload, copy, move, or delete source videos or source
directories. For a single file, deleting the camera removes only the camera
configuration and the generated gap and playlist under
`/config/.local_video_loop/<camera>/`. The file remains in `/media/frigate` and
can be selected again later.

For a directory source, Frigate reads the source files in place and writes
transcoded intermediates, the gap, the manifest, and the playlist under
`/config/.local_video_loop/<camera>/`. Deleting the camera removes only those
generated files. The source directory and its contents remain unchanged.

Do not edit or delete source files while the camera is running. A single-file
camera stops producing frames if its file changes or disappears until the file
is restored or the camera is reconfigured. A directory source is rescanned at
the next Frigate startup, so add, remove, or replace files between restarts.
