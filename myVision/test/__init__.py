import os
from pathlib import Path

from myVision.config.config import stream_info_retriever
from myVision.detectors import detector_config


def _unreachable_stream_info(ffmpeg, path: str) -> dict:
    return {"width": 0, "height": 0, "fourcc": None}


# Validating a camera without detect dimensions probes its stream. Test streams
# are unreachable, so return the failed probe result instead of waiting ~12s per
# stream for ffprobe to time out
stream_info_retriever.get_stream_info = _unreachable_stream_info

# The container image places labelmaps at the filesystem root while source
# checkouts keep them at the repository root. Tests must not require a
# developer machine to provision /labelmap.txt.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_TEST_LABELMAP_FALLBACKS = {
    "/labelmap.txt": _REPO_ROOT / "labelmap.txt",
    "/audio-labelmap.txt": _REPO_ROOT / "audio-labelmap.txt",
}
_ORIGINAL_LOAD_LABELS = detector_config.load_labels


def _load_labels_with_fixture(path, *args, **kwargs):
    fallback = _TEST_LABELMAP_FALLBACKS.get(path) if isinstance(path, str) else None
    if fallback is not None and not os.path.exists(path):
        path = str(fallback)
    return _ORIGINAL_LOAD_LABELS(path, *args, **kwargs)


detector_config.load_labels = _load_labels_with_fixture
