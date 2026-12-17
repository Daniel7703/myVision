---
name: video-analysis
description: Analyze uploaded video attachments when the user asks what a video shows or asks to inspect specific frames, times, or intervals.
---

# Video analysis

Use this skill when a user message includes a video attachment, or when the user
asks to look at, describe, or answer questions about an uploaded video.

Frigate tools reach you with the `mcp_frigate_` prefix. The names below are the
Frigate tool names.

## Steps

1. Read the video metadata from the attachment message: attachment ID, name,
   duration, and resolution. Do not guess values that are not provided.
2. Turn the user's request into frame sampling parameters:
   - If the user specifies a total number of frames, pass `frame_count`.
   - If the user specifies an interval such as "one frame per second" or
     "every 5 seconds", pass `interval_seconds`.
   - If the user limits the part of the video to inspect, pass
     `start_seconds` and/or `end_seconds`.
   - `frame_count` and `interval_seconds` cannot be used together.
3. Call `get_video_attachment_frames` with `attachment_id` and the parameters
   from step 2. If the user did not specify how many frames or what interval to
   use, rely on the default of 8 frames per minute. A single video request may
   return at most 120 frames.
4. Inspect every returned frame and use the timestamp text attached to each
   frame when describing when something happens. Fetch additional frames only
   when the user asks for a different count, interval, or time range.
5. If the tool returns an error such as an unsupported parameter combination,
   an invalid time range, or too many requested frames, explain the limit and
   suggest narrowing the time range or increasing the interval. If no frames
   are available, say so and do not invent details from a video you did not
   see.

## Rules

- These tools only read an attachment that belongs to the current conversation.
  Do not pass file paths or guess attachment IDs.
- Keep timestamps exactly as returned by the tool. Do not claim to have seen a
  frame that was not returned.
- Text-only messages and existing event tools are unaffected. Continue to use
  the appropriate skill for camera events or tuning.
