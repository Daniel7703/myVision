"""Whole frame transform filters for the ffmpeg based output paths.

Recording and export are produced by ffmpeg rather than by an in-process
frame, so their transform is a filter in the command. A filter needs decoded
frames, which a stream copy cannot give, so these helpers replace a copied
video codec with a software encoder. Only a whole frame transform can be
expressed this way, so a region mode without same frame detections is handled
by the configured no region fallback.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from myVision.frame_privacy.kinds import get_kind

if TYPE_CHECKING:
    from myVision.config.frame_privacy import FramePrivacySettings

logger = logging.getLogger(__name__)

__all__ = [
    "TRANSFORM_ENCODE_ARGS",
    "add_whole_frame_filter",
    "record_output_args",
    "resolve_whole_frame_filter",
]

# A filter cannot be applied to a copied stream, so a transformed output is
# encoded again. libx264 ships with every ffmpeg build this project uses.
TRANSFORM_ENCODE_ARGS: tuple[str, ...] = (
    "-c:v",
    "libx264",
    "-preset",
    "veryfast",
    "-crf",
    "23",
)

_ALL_CODEC_FLAGS = frozenset({"-c", "-codec"})
_VIDEO_CODEC_FLAGS = frozenset({"-c:v", "-codec:v"})
_FILTER_FLAGS = frozenset({"-vf", "-filter:v"})


def _is_copy_flag(args: list[str], index: int, flags: frozenset[str]) -> bool:
    """Whether the flag at index selects a copied stream."""
    return (
        args[index].lower() in flags
        and index + 1 < len(args)
        and args[index + 1].lower() == "copy"
    )


def _drop_video_copy(args: list[str]) -> list[str]:
    """Return the args without a video stream copy.

    A copy of every stream keeps the audio as it is, so only the video has to
    be encoded again by the caller.
    """
    kept: list[str] = []
    index = 0

    while index < len(args):
        if _is_copy_flag(args, index, _ALL_CODEC_FLAGS):
            kept.extend(["-c:a", "copy"])
            index += 2
            continue

        if _is_copy_flag(args, index, _VIDEO_CODEC_FLAGS):
            index += 2
            continue

        kept.append(args[index])
        index += 1

    return kept


def _has_video_encoder(args: list[str]) -> bool:
    """Whether the args already name a video codec."""
    for index, token in enumerate(args):
        if token.lower() in _VIDEO_CODEC_FLAGS:
            return True

        if token.lower() in _ALL_CODEC_FLAGS and index + 1 < len(args):
            return True

    return False


def _add_filter(args: list[str], filter_expr: str) -> list[str]:
    """Return the args with the filter first in the output filter chain.

    The transform acts on the frame the source gives, so it runs before the
    scale, pad or crop the command already asks for.
    """
    with_filter = list(args)

    for index, token in enumerate(with_filter):
        if token.lower() in _FILTER_FLAGS and index + 1 < len(with_filter):
            existing = with_filter[index + 1].strip()

            if existing:
                with_filter[index + 1] = f"{filter_expr},{existing}"
            else:
                with_filter[index + 1] = filter_expr

            return with_filter

    with_filter.extend(["-vf", filter_expr])
    return with_filter


def _output_start(args: list[str]) -> int:
    """Return the index where the output options of a command begin.

    Input options may name a decoder with the same flag an output uses to name
    an encoder, so only the options after the last input are touched.
    """
    for index in range(len(args) - 2, -1, -1):
        if args[index] == "-i":
            return index + 2

    return 0


def record_output_args(record_args: list[str], filter_expr: str) -> list[str]:
    """Return record output args that apply a whole frame filter.

    Args:
        record_args: The record output args of the camera
        filter_expr: The filter that applies the camera's transform

    Returns:
        Output args that filter every frame and encode the video again
    """
    options = _add_filter(_drop_video_copy(record_args), filter_expr)

    if not _has_video_encoder(options):
        options.extend(TRANSFORM_ENCODE_ARGS)

    return options


def add_whole_frame_filter(ffmpeg_cmd: list[str], filter_expr: str) -> list[str]:
    """Return an export command whose output holds transformed pixels.

    Args:
        ffmpeg_cmd: The built command, whose last element is the output path
        filter_expr: The filter that applies the camera's transform

    Returns:
        The command with the filter applied and a copied video re-encoded
    """
    if not ffmpeg_cmd:
        return list(ffmpeg_cmd)

    start = _output_start(ffmpeg_cmd[:-1])
    options = _add_filter(_drop_video_copy(ffmpeg_cmd[start:-1]), filter_expr)

    if not _has_video_encoder(options):
        options.extend(TRANSFORM_ENCODE_ARGS)

    return ffmpeg_cmd[:start] + options + [ffmpeg_cmd[-1]]


def resolve_whole_frame_filter(
    settings: FramePrivacySettings,
) -> tuple[str | None, str | None]:
    """Return the filter of a whole frame product, and why it is unavailable.

    An ffmpeg product has no per frame detections, so a region mode is handled
    by the configured no region fallback.

    Args:
        settings: The resolved settings of the camera

    Returns:
        The filter expression, or None together with the readable reason the
        product cannot be transformed
    """
    # imported here so that config validation never has to import this module
    from myVision.config.frame_privacy import (
        NoRegionFallbackEnum,
        RegionModeEnum,
    )

    spec = get_kind(settings.kind)

    if spec is None:
        return None, f"transform kind '{settings.kind}' is not registered"

    if spec.ffmpeg_filter is None:
        reason = spec.unavailable_reason or (
            f"transform kind '{settings.kind}' cannot be applied by ffmpeg"
        )
        return None, reason

    if (
        settings.region_mode == RegionModeEnum.detections
        and settings.no_region_fallback == NoRegionFallbackEnum.untransformed
    ):
        return None, (
            "an ffmpeg product has no per frame detections and the no region "
            "fallback is untransformed"
        )

    return spec.ffmpeg_filter(settings.params), None
