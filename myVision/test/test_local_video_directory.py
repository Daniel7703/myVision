"""Tests for local video directory discovery and ordering."""

import json
import shutil
import subprocess as sp
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from myVision.util import local_video_directory
from myVision.util.services import ffprobe_stream


class TestNaturalSort(unittest.TestCase):
    def test_orders_numeric_parts_by_value(self):
        names = ["clip10.mp4", "clip2.mp4", "clip1.mp4"]

        ordered = sorted(names, key=local_video_directory.natural_sort_key)

        self.assertEqual(ordered, ["clip1.mp4", "clip2.mp4", "clip10.mp4"])

    def test_is_case_insensitive(self):
        names = ["Beta.mp4", "alpha10.mp4", "Alpha2.mp4"]

        ordered = sorted(names, key=local_video_directory.natural_sort_key)

        self.assertEqual(ordered, ["Alpha2.mp4", "alpha10.mp4", "Beta.mp4"])

    def test_ties_fall_back_to_original_name(self):
        paths = [Path("clip2.mp4"), Path("clip02.mp4")]

        ordered = local_video_directory.sort_video_paths(paths)

        self.assertEqual(
            [path.name for path in ordered],
            ["clip02.mp4", "clip2.mp4"],
        )
        self.assertEqual(
            local_video_directory.natural_sort_key("clip02.mp4"),
            local_video_directory.natural_sort_key("clip2.mp4"),
        )


class TestScanDirectoryVideos(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name).resolve() / "clips"
        self.root.mkdir()
        self.addCleanup(self.temp_dir.cleanup)

    def create_video(self, name: str, content: bytes = b"video") -> Path:
        path = self.root / name
        path.write_bytes(content)
        return path

    def test_returns_supported_files_in_natural_order(self):
        self.create_video("clip10.mp4")
        self.create_video("clip2.mkv", b"other")
        self.create_video("clip1.mov")

        videos = local_video_directory.scan_directory_videos(self.root)

        self.assertEqual(
            [path.name for path in videos],
            ["clip1.mov", "clip2.mkv", "clip10.mp4"],
        )

    def test_skips_hidden_symlinks_subdirectories_and_unsupported_files(self):
        first = self.create_video("clip1.mp4")
        self.create_video("clip2.mkv")
        (self.root / ".hidden.mp4").write_bytes(b"video")
        (self.root / "notes.txt").write_text("not a video")
        (self.root / "empty.mp4").write_bytes(b"")
        nested = self.root / "nested"
        nested.mkdir()
        (nested / "clip3.mp4").write_bytes(b"video")
        (self.root / "link.mp4").symlink_to(first)

        videos = local_video_directory.scan_directory_videos(self.root)

        self.assertEqual([path.name for path in videos], ["clip1.mp4", "clip2.mkv"])

    def test_skips_unreadable_files(self):
        blocked = self.create_video("blocked.mp4")
        self.create_video("open.mp4")
        real_open = open

        def open_for_scan(path, *args, **kwargs):
            if Path(path) == blocked:
                raise PermissionError
            return real_open(path, *args, **kwargs)

        with patch("builtins.open", side_effect=open_for_scan):
            videos = local_video_directory.scan_directory_videos(self.root)

        self.assertEqual([path.name for path in videos], ["open.mp4"])

    def test_strict_scan_rejects_empty_video(self):
        self.create_video("empty.mp4", b"")

        with self.assertRaises(
            local_video_directory.LocalVideoDirectoryError
        ) as context:
            local_video_directory.scan_directory_videos(self.root, strict=True)

        self.assertEqual(context.exception.code, "empty_file")
        self.assertIn("empty.mp4", context.exception.message)

    def test_strict_scan_rejects_unreadable_video(self):
        blocked = self.create_video("blocked.mp4")
        self.create_video("open.mp4")
        real_open = open

        def open_for_scan(path, *args, **kwargs):
            if Path(path) == blocked:
                raise PermissionError
            return real_open(path, *args, **kwargs)

        with patch("builtins.open", side_effect=open_for_scan):
            with self.assertRaises(
                local_video_directory.LocalVideoDirectoryError
            ) as context:
                local_video_directory.scan_directory_videos(self.root, strict=True)

        self.assertEqual(context.exception.code, "unreadable")
        self.assertIn("blocked.mp4", context.exception.message)

    def test_strict_scan_still_skips_symlinks_and_unsupported_files(self):
        first = self.create_video("clip1.mp4")
        (self.root / "notes.txt").write_text("not a video")
        (self.root / "link.mp4").symlink_to(first)

        videos = local_video_directory.scan_directory_videos(self.root, strict=True)

        self.assertEqual([path.name for path in videos], ["clip1.mp4"])

    def test_empty_directory_returns_empty_list(self):
        self.assertEqual(local_video_directory.scan_directory_videos(self.root), [])

    def test_missing_directory_raises_os_error(self):
        with self.assertRaises(OSError):
            local_video_directory.scan_directory_videos(self.root / "missing")

    def test_is_local_video_file_rejects_symlink_and_empty_file(self):
        target = self.create_video("target.mp4")
        link = self.root / "link.mp4"
        link.symlink_to(target)
        empty = self.create_video("empty.mp4", b"")

        self.assertTrue(local_video_directory.is_local_video_file(target))
        self.assertFalse(local_video_directory.is_local_video_file(link))
        self.assertFalse(local_video_directory.is_local_video_file(empty))


class TestTranscodeTarget(unittest.TestCase):
    def test_caps_resolution_at_1080p(self):
        target = local_video_directory.choose_transcode_target(
            {"width": 3840, "height": 2160, "fps": 60}
        )

        self.assertEqual((target.width, target.height), (1920, 1080))
        self.assertEqual(target.fps, 30.0)

    def test_keeps_smaller_resolution_and_frame_rate(self):
        target = local_video_directory.choose_transcode_target(
            {"width": 640, "height": 480, "fps": 12.5}
        )

        self.assertEqual((target.width, target.height), (640, 480))
        self.assertEqual(target.fps, 12.5)

    def test_rounds_odd_dimensions_down_to_even(self):
        target = local_video_directory.choose_transcode_target(
            {"width": 641, "height": 481, "fps": 10}
        )

        self.assertEqual((target.width, target.height), (640, 480))

    def test_clamps_frame_rate_to_range(self):
        low = local_video_directory.choose_transcode_target(
            {"width": 640, "height": 480, "fps": 0.25}
        )
        high = local_video_directory.choose_transcode_target(
            {"width": 640, "height": 480, "fps": 120}
        )

        self.assertEqual(low.fps, 1.0)
        self.assertEqual(high.fps, 30.0)

    def test_rejects_invalid_dimensions(self):
        with self.assertRaises(
            local_video_directory.LocalVideoDirectoryError
        ) as context:
            local_video_directory.choose_transcode_target(
                {"width": 0, "height": 480, "fps": 10}
            )

        self.assertEqual(context.exception.code, "transcode_failed")


class TestTranscodeCommand(unittest.TestCase):
    def setUp(self):
        self.ffmpeg = SimpleNamespace(ffmpeg_path="ffmpeg")
        self.target = local_video_directory.TranscodeTarget(640, 480, 10.0)
        self.source = Path("/media/frigate/clips/clip1.mp4")
        self.destination = Path("/config/.local_video_loop/demo/media/clip1.mkv")

    def test_adds_silent_audio_when_source_has_none(self):
        command = local_video_directory.build_transcode_command(
            self.ffmpeg,
            self.source,
            self.destination,
            self.target,
            has_audio=False,
        )
        joined = " ".join(command)

        self.assertIn(
            "anullsrc=channel_layout=stereo:sample_rate=48000",
            joined,
        )
        self.assertIn("-map 1:a:0", joined)
        self.assertIn("-shortest", command)
        self.assertIn("libx264", command)
        self.assertIn("yuv420p", command)
        self.assertIn("aac", command)

    def test_uses_source_audio_when_present(self):
        command = local_video_directory.build_transcode_command(
            self.ffmpeg,
            self.source,
            self.destination,
            self.target,
            has_audio=True,
        )
        joined = " ".join(command)

        self.assertNotIn("anullsrc", joined)
        self.assertNotIn("-shortest", command)
        self.assertIn("-map 0:a:0", joined)

    def test_scales_and_pads_to_target(self):
        command = local_video_directory.build_transcode_command(
            self.ffmpeg,
            self.source,
            self.destination,
            self.target,
            has_audio=True,
        )
        video_filter = command[command.index("-vf") + 1]

        self.assertIn(
            "scale=640:480:force_original_aspect_ratio=decrease", video_filter
        )
        self.assertIn("pad=640:480:(ow-iw)/2:(oh-ih)/2", video_filter)
        self.assertIn("setsar=1", video_filter)
        self.assertIn("fps=10", video_filter)


@unittest.skipUnless(
    shutil.which("ffmpeg") and shutil.which("ffprobe"),
    "ffmpeg and ffprobe are required for transcode integration tests",
)
class TestTranscodeLocalVideo(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.addCleanup(self.temp_dir.cleanup)
        self.ffmpeg = SimpleNamespace(
            ffmpeg_path=shutil.which("ffmpeg"),
            ffprobe_path=shutil.which("ffprobe"),
        )
        self.target = local_video_directory.TranscodeTarget(640, 480, 10.0)

    def generate_video(self, name: str, args: list[str]) -> Path:
        path = self.root / name
        completed = sp.run(
            [
                self.ffmpeg.ffmpeg_path,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                *args,
                str(path),
            ],
            capture_output=True,
            timeout=60,
        )
        if completed.returncode != 0:
            self.skipTest(f"ffmpeg could not generate {name}: {completed.stderr!r}")

        return path

    def probe(self, path: Path) -> tuple[dict, dict]:
        completed = ffprobe_stream(self.ffmpeg, str(path), detailed=True)
        self.assertEqual(completed.returncode, 0)
        payload = json.loads(completed.stdout)
        streams = payload.get("streams") or []
        video = next(stream for stream in streams if stream["codec_type"] == "video")
        audio = next(stream for stream in streams if stream["codec_type"] == "audio")
        return video, audio

    def probe_entry(self, path: Path) -> dict:
        completed = ffprobe_stream(self.ffmpeg, str(path), detailed=True)
        self.assertEqual(completed.returncode, 0)
        payload = json.loads(completed.stdout)
        streams = payload.get("streams") or []
        video = next(stream for stream in streams if stream["codec_type"] == "video")
        audio = next(
            (stream for stream in streams if stream["codec_type"] == "audio"),
            None,
        )
        duration = float((payload.get("format") or {}).get("duration") or 0)

        return {
            "name": path.name,
            "path": str(path),
            "size": path.stat().st_size,
            "modified_at": "",
            "video": {
                "codec": video.get("codec_name"),
                "width": video.get("width"),
                "height": video.get("height"),
                "fps": local_video_directory._stream_fps(video),
                "duration": duration,
                "pixel_format": video.get("pix_fmt"),
            },
            "audio": {
                "has_audio": audio is not None,
                "codec": (audio or {}).get("codec_name"),
                "sample_rate": (audio or {}).get("sample_rate"),
                "channel_layout": (audio or {}).get("channel_layout"),
                "channels": (audio or {}).get("channels"),
            },
            "container": {
                "format": (payload.get("format") or {}).get("format_name"),
                "duration": duration,
                "size": path.stat().st_size,
            },
        }

    def stream_parameters(self, path: Path) -> dict:
        video, audio = self.probe(path)

        return {
            "video_codec": video["codec_name"],
            "width": video["width"],
            "height": video["height"],
            "fps": round(local_video_directory._stream_fps(video) or 0, 2),
            "pix_fmt": video["pix_fmt"],
            "audio_codec": audio["codec_name"],
            "sample_rate": int(audio["sample_rate"]),
            "channels": audio["channels"],
        }

    def test_normalizes_different_sources_to_identical_parameters(self):
        first = self.generate_video(
            "clip1.mp4",
            [
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=640x480:rate=10:duration=1",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=1",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-shortest",
            ],
        )
        second = self.generate_video(
            "clip2.mkv",
            [
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=1280x720:rate=25:duration=1",
                "-c:v",
                "mpeg4",
                "-q:v",
                "5",
                "-an",
            ],
        )
        third = self.generate_video(
            "clip10.mp4",
            [
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=320x240:rate=30:duration=1",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=880:duration=1",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-ar",
                "44100",
                "-ac",
                "1",
                "-shortest",
            ],
        )

        media = self.root / "media"
        parameters: list[dict] = []
        for source in (first, second, third):
            destination = media / f"{source.stem}.mkv"
            local_video_directory.transcode_local_video(
                self.ffmpeg,
                source,
                destination,
                self.target,
                has_audio=source.suffix == ".mp4",
            )
            video, audio = self.probe(destination)
            parameters.append(
                {
                    "codec": video["codec_name"],
                    "width": video["width"],
                    "height": video["height"],
                    "pix_fmt": video["pix_fmt"],
                    "audio_codec": audio["codec_name"],
                    "sample_rate": int(audio["sample_rate"]),
                    "channels": audio["channels"],
                }
            )

        self.assertEqual(parameters[0], parameters[1])
        self.assertEqual(parameters[1], parameters[2])
        self.assertEqual(
            parameters[0],
            {
                "codec": "h264",
                "width": 640,
                "height": 480,
                "pix_fmt": "yuv420p",
                "audio_codec": "aac",
                "sample_rate": 48000,
                "channels": 2,
            },
        )

    def test_failed_transcode_removes_partial_output(self):
        source = self.root / "broken.mp4"
        source.write_bytes(b"not a video")
        destination = self.root / "media" / "broken.mkv"

        with self.assertRaises(
            local_video_directory.LocalVideoDirectoryError
        ) as context:
            local_video_directory.transcode_local_video(
                self.ffmpeg,
                source,
                destination,
                self.target,
                has_audio=False,
            )

        self.assertEqual(context.exception.code, "transcode_failed")
        self.assertIn("broken.mp4", context.exception.message)
        self.assertFalse(destination.exists())

    def test_prepares_gap_manifest_and_intermediates(self):
        source_dir = self.root / "clips"
        source_dir.mkdir()
        first = self.generate_video(
            "clip1.mp4",
            [
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=640x480:rate=10:duration=1",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=1",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-ar",
                "44100",
                "-ac",
                "1",
                "-shortest",
            ],
        )
        second = self.generate_video(
            "clip10.mp4",
            [
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=1280x720:rate=25:duration=1",
                "-c:v",
                "mpeg4",
                "-q:v",
                "5",
                "-an",
            ],
        )
        probed = [self.probe_entry(first), self.probe_entry(second)]
        target = local_video_directory.choose_transcode_target(probed[0]["video"])
        managed = self.root / "managed"
        managed.mkdir()

        manifest = local_video_directory.prepare_directory_media(
            self.ffmpeg,
            source_dir,
            probed,
            target,
            managed,
        )

        self.assertEqual(manifest["version"], 1)
        self.assertEqual(manifest["source_type"], "directory")
        self.assertEqual(manifest["source_path"], str(source_dir))
        self.assertEqual(manifest["gap_seconds"], 5)
        self.assertEqual(
            manifest["target"],
            {
                "width": 640,
                "height": 480,
                "fps": 10.0,
                "video_codec": "h264",
                "pixel_format": "yuv420p",
                "audio_codec": "aac",
                "sample_rate": 48000,
                "channels": 2,
            },
        )
        self.assertEqual(
            [entry["name"] for entry in manifest["files"]],
            ["clip1.mp4", "clip10.mp4"],
        )
        source_sizes = {
            first.name: first.stat().st_size,
            second.name: second.stat().st_size,
        }
        for entry in manifest["files"]:
            self.assertTrue((managed / entry["intermediate"]).is_file())
            self.assertGreater(entry["duration"], 0)
            self.assertEqual(entry["size"], source_sizes[entry["name"]])
            self.assertGreater(entry["mtime_ns"], 0)

        gap_duration = float(
            (
                json.loads(
                    ffprobe_stream(
                        self.ffmpeg, str(managed / "gap.mkv"), detailed=True
                    ).stdout
                ).get("format")
                or {}
            ).get("duration")
        )
        self.assertGreaterEqual(gap_duration, 4.5)
        self.assertLessEqual(gap_duration, 6.0)

        expected_parameters = {
            "video_codec": "h264",
            "width": 640,
            "height": 480,
            "fps": 10.0,
            "pix_fmt": "yuv420p",
            "audio_codec": "aac",
            "sample_rate": 48000,
            "channels": 2,
        }
        self.assertEqual(
            self.stream_parameters(managed / "gap.mkv"),
            expected_parameters,
        )
        for entry in manifest["files"]:
            self.assertEqual(
                self.stream_parameters(managed / entry["intermediate"]),
                expected_parameters,
            )

        stored = json.loads((managed / "manifest.json").read_text())
        self.assertEqual(stored, manifest)

    def test_failed_directory_prepare_cleans_partial_output(self):
        good = self.generate_video(
            "clip1.mp4",
            [
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=640x480:rate=10:duration=1",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-an",
            ],
        )
        broken = self.root / "clip2.mp4"
        broken.write_bytes(b"not a video")
        probed = [
            self.probe_entry(good),
            {
                "name": "clip2.mp4",
                "path": str(broken),
                "size": broken.stat().st_size,
                "modified_at": "",
                "video": {
                    "width": 640,
                    "height": 480,
                    "fps": 10.0,
                    "duration": 1.0,
                },
                "audio": {"has_audio": False},
                "container": {"duration": 1.0},
            },
        ]
        target = local_video_directory.choose_transcode_target(probed[0]["video"])
        managed = self.root / "managed"
        managed.mkdir()

        with self.assertRaises(
            local_video_directory.LocalVideoDirectoryError
        ) as context:
            local_video_directory.prepare_directory_media(
                self.ffmpeg,
                self.root / "clips",
                probed,
                target,
                managed,
            )

        self.assertEqual(context.exception.code, "transcode_failed")
        self.assertIn("clip2.mp4", context.exception.message)
        self.assertFalse((managed / "gap.mkv").exists())
        self.assertFalse((managed / "manifest.json").exists())
        self.assertFalse((managed / "media").exists())


class TestDirectoryManifest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.addCleanup(self.temp_dir.cleanup)
        self.target = local_video_directory.TranscodeTarget(640, 480, 10.0)

    def write_manifest(self, payload) -> Path:
        path = self.root / "manifest.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def valid_manifest(self) -> dict:
        return {
            "version": local_video_directory.LOCAL_VIDEO_MANIFEST_VERSION,
            "source_type": "directory",
            "source_path": "/media/frigate/clips",
            "target": local_video_directory.manifest_target(self.target),
            "files": [],
            "gap_seconds": 5,
        }

    def test_reads_valid_manifest(self):
        payload = self.valid_manifest()
        path = self.write_manifest(payload)

        self.assertEqual(local_video_directory.read_directory_manifest(path), payload)

    def test_rejects_missing_corrupt_and_unsupported_manifests(self):
        self.assertIsNone(
            local_video_directory.read_directory_manifest(self.root / "missing.json")
        )

        corrupt = self.root / "corrupt.json"
        corrupt.write_text("{not json", encoding="utf-8")
        self.assertIsNone(local_video_directory.read_directory_manifest(corrupt))

        wrong_version = self.valid_manifest()
        wrong_version["version"] = 99
        self.assertIsNone(
            local_video_directory.read_directory_manifest(
                self.write_manifest(wrong_version)
            )
        )

        wrong_type = self.valid_manifest()
        wrong_type["source_type"] = "file"
        self.assertIsNone(
            local_video_directory.read_directory_manifest(
                self.write_manifest(wrong_type)
            )
        )

        bad_files = self.valid_manifest()
        bad_files["files"] = "nope"
        self.assertIsNone(
            local_video_directory.read_directory_manifest(
                self.write_manifest(bad_files)
            )
        )

    def test_resolves_only_media_entries_inside_the_managed_directory(self):
        managed = self.root / "managed"
        media = managed / "media"
        media.mkdir(parents=True)
        intermediate = media / "clip.mkv"
        intermediate.write_bytes(b"video")

        self.assertEqual(
            local_video_directory.manifest_intermediate_path(managed, "media/clip.mkv"),
            intermediate,
        )

        outside = self.root / "outside.mkv"
        outside.write_bytes(b"video")
        (media / "link.mkv").symlink_to(outside)

        for relative in (
            "../outside.mkv",
            str(outside),
            "other/clip.mkv",
            "media/nested/clip.mkv",
            "media/link.mkv",
            "media/missing.mkv",
            "",
            None,
        ):
            with self.subTest(relative=relative):
                self.assertIsNone(
                    local_video_directory.manifest_intermediate_path(managed, relative)
                )

    def write_previous_loop(self, source_directory: Path, files: list[Path]) -> Path:
        managed = self.root / "previous"
        media = managed / "media"
        media.mkdir(parents=True)
        entries = []

        for path in files:
            entry_stat = path.stat()
            name = local_video_directory.intermediate_name(
                path.name,
                entry_stat.st_size,
                entry_stat.st_mtime_ns,
                self.target,
            )
            (media / name).write_bytes(f"intermediate:{path.name}".encode())
            entries.append(
                {
                    "name": path.name,
                    "size": entry_stat.st_size,
                    "mtime_ns": entry_stat.st_mtime_ns,
                    "duration": 1.0,
                    "intermediate": f"media/{name}",
                }
            )

        local_video_directory.write_directory_manifest(
            managed / "manifest.json",
            local_video_directory.build_directory_manifest(
                source_directory, self.target, entries
            ),
        )
        return managed

    def test_reuses_only_matching_fingerprints(self):
        source_dir = self.root / "clips"
        source_dir.mkdir()
        first = source_dir / "clip1.mp4"
        first.write_bytes(b"first")
        second = source_dir / "clip2.mp4"
        second.write_bytes(b"second")
        managed = self.write_previous_loop(source_dir, [first, second])
        manifest = local_video_directory.read_directory_manifest(
            managed / "manifest.json"
        )

        reusable = local_video_directory.reusable_intermediates(
            manifest, managed, self.target
        )

        self.assertEqual(len(reusable), 2)

        second.write_bytes(b"second-changed")
        changed_name = local_video_directory.intermediate_name(
            second.name,
            second.stat().st_size,
            second.stat().st_mtime_ns,
            self.target,
        )
        self.assertNotIn(changed_name, reusable)
        self.assertIn(
            local_video_directory.intermediate_name(
                first.name, first.stat().st_size, first.stat().st_mtime_ns, self.target
            ),
            reusable,
        )

        changed_target = local_video_directory.TranscodeTarget(320, 240, 10.0)
        self.assertEqual(
            local_video_directory.reusable_intermediates(
                manifest, managed, changed_target
            ),
            {},
        )

    def test_rejects_manifest_entries_that_escape_media(self):
        source_dir = self.root / "clips"
        source_dir.mkdir()
        first = source_dir / "clip1.mp4"
        first.write_bytes(b"first")
        managed = self.write_previous_loop(source_dir, [first])
        manifest = local_video_directory.read_directory_manifest(
            managed / "manifest.json"
        )
        manifest["files"][0]["intermediate"] = "../outside.mkv"

        self.assertEqual(
            local_video_directory.reusable_intermediates(
                manifest, managed, self.target
            ),
            {},
        )

    def test_prepare_reuses_adds_changes_and_drops_deleted_files(self):
        source_dir = self.root / "clips"
        source_dir.mkdir()
        kept = source_dir / "clip1.mp4"
        kept.write_bytes(b"kept")
        changed = source_dir / "clip2.mp4"
        changed.write_bytes(b"changed")
        deleted = source_dir / "clip3.mp4"
        deleted.write_bytes(b"deleted")
        managed = self.write_previous_loop(source_dir, [kept, changed, deleted])
        previous_manifest = local_video_directory.read_directory_manifest(
            managed / "manifest.json"
        )
        reusable = local_video_directory.reusable_intermediates(
            previous_manifest, managed, self.target
        )

        added = source_dir / "clip10.mp4"
        added.write_bytes(b"added")
        changed.write_bytes(b"changed-again")
        deleted.unlink()

        probed = [
            {
                "path": str(kept),
                "size": kept.stat().st_size,
                "video": {"duration": 1.0},
                "audio": {"has_audio": False},
            },
            {
                "path": str(changed),
                "size": changed.stat().st_size,
                "video": {"duration": 2.0},
                "audio": {"has_audio": True},
            },
            {
                "path": str(added),
                "size": added.stat().st_size,
                "video": {"duration": 3.0},
                "audio": {"has_audio": False},
            },
        ]

        destination = self.root / "rebuilt"
        transcoded: list[str] = []

        def fake_transcode(ffmpeg, source, output, target, *, has_audio):
            transcoded.append(source.name)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(f"new:{source.name}".encode())

        def fake_gap(ffmpeg, target, output):
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"gap")
            return output

        with (
            patch.object(
                local_video_directory,
                "transcode_local_video",
                side_effect=fake_transcode,
            ),
            patch.object(
                local_video_directory,
                "generate_directory_gap",
                side_effect=fake_gap,
            ),
        ):
            manifest = local_video_directory.prepare_directory_media(
                object(),
                source_dir,
                probed,
                self.target,
                destination,
                reusable=reusable,
            )

        self.assertEqual(transcoded, ["clip2.mp4", "clip10.mp4"])
        self.assertEqual(
            [entry["name"] for entry in manifest["files"]],
            ["clip1.mp4", "clip2.mp4", "clip10.mp4"],
        )

        kept_name = local_video_directory.intermediate_name(
            kept.name, kept.stat().st_size, kept.stat().st_mtime_ns, self.target
        )
        self.assertEqual(
            (destination / "media" / kept_name).read_bytes(),
            b"intermediate:clip1.mp4",
        )

        rebuilt_names = {path.name for path in (destination / "media").iterdir()}
        self.assertEqual(len(rebuilt_names), 3)
        deleted_name = local_video_directory.intermediate_name(
            deleted.name,
            len(b"deleted"),
            previous_manifest["files"][2]["mtime_ns"],
            self.target,
        )
        self.assertNotIn(deleted_name, rebuilt_names)
