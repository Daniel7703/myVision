"""Tests for remote edge loopback camera source rewriting."""

from __future__ import annotations

import unittest

from myVision.scale.edge_source import (
    control_plane_host,
    is_loopback_host,
    rewrite_desired_state_sources,
    rewrite_loopback_source_url,
)


class TestEdgeSourceRewriting(unittest.TestCase):
    def test_loopback_host_detection(self) -> None:
        for host in (
            "localhost",
            "LOCALHOST.",
            "edge.localhost",
            "127.0.0.1",
            "127.1.2.3",
            "::1",
            "[::1]",
            "0.0.0.0",
            "::",
        ):
            with self.subTest(host=host):
                self.assertTrue(is_loopback_host(host))
        for host in ("", "10.0.0.5", "192.168.1.19", "example.com", "fd00::1"):
            with self.subTest(host=host):
                self.assertFalse(is_loopback_host(host))

    def test_rewrite_loopback_source_url_preserves_parts(self) -> None:
        self.assertEqual(
            rewrite_loopback_source_url("rtsp://127.0.0.1:8554/webcam", "192.168.1.19"),
            "rtsp://192.168.1.19:8554/webcam",
        )
        self.assertEqual(
            rewrite_loopback_source_url(
                "rtsp://user:pass@localhost:8554/stream?x=1#frag",
                "192.168.1.19",
            ),
            "rtsp://user:pass@192.168.1.19:8554/stream?x=1#frag",
        )
        self.assertEqual(
            rewrite_loopback_source_url("rtsp://[::1]:8554/webcam", "192.168.1.19"),
            "rtsp://192.168.1.19:8554/webcam",
        )
        self.assertEqual(
            rewrite_loopback_source_url("rtsp://0.0.0.0:8554/webcam", "fd00::1"),
            "rtsp://[fd00::1]:8554/webcam",
        )
        self.assertEqual(
            rewrite_loopback_source_url("rtsp://10.0.0.5:554/stream", "192.168.1.19"),
            "rtsp://10.0.0.5:554/stream",
        )
        self.assertEqual(
            rewrite_loopback_source_url("not a url", "192.168.1.19"),
            "not a url",
        )
        self.assertEqual(
            rewrite_loopback_source_url(
                "rtsp://127.0.0.1:99999/webcam", "192.168.1.19"
            ),
            "rtsp://127.0.0.1:99999/webcam",
        )
        self.assertEqual(
            rewrite_loopback_source_url("rtsp://127.0.0.1:8554/webcam", ""),
            "rtsp://127.0.0.1:8554/webcam",
        )

    def test_control_plane_host(self) -> None:
        self.assertEqual(
            control_plane_host("ws://192.168.1.19:5001/edge/connect"),
            "192.168.1.19",
        )
        self.assertEqual(
            control_plane_host("wss://[fd00::1]:5001/edge/connect"),
            "fd00::1",
        )
        self.assertIsNone(control_plane_host(""))
        self.assertIsNone(control_plane_host("not a url"))

    def test_rewrite_desired_state_sources_returns_deep_copy(self) -> None:
        payload = {
            "node_id": "edge-a",
            "cameras": [
                {
                    "camera_id": "front_door",
                    "config": {
                        "name": "Front Door",
                        "ffmpeg": {
                            "inputs": [
                                {
                                    "path": "rtsp://127.0.0.1:8554/webcam",
                                    "roles": ["detect"],
                                },
                                {
                                    "path": "rtsp://10.0.0.5:554/stream",
                                    "roles": ["record"],
                                },
                            ]
                        },
                    },
                },
                {"camera_id": "garage", "config": {"name": "Garage"}},
            ],
        }
        transformed = rewrite_desired_state_sources(
            payload,
            "ws://192.168.1.19:5001/edge/connect",
        )
        inputs = transformed["cameras"][0]["config"]["ffmpeg"]["inputs"]
        self.assertEqual(inputs[0]["path"], "rtsp://192.168.1.19:8554/webcam")
        self.assertEqual(inputs[1]["path"], "rtsp://10.0.0.5:554/stream")
        self.assertEqual(transformed["cameras"][1], payload["cameras"][1])
        original_inputs = payload["cameras"][0]["config"]["ffmpeg"]["inputs"]
        self.assertEqual(original_inputs[0]["path"], "rtsp://127.0.0.1:8554/webcam")
        self.assertIsNot(
            transformed["cameras"][0]["config"]["ffmpeg"]["inputs"],
            original_inputs,
        )

        unchanged = rewrite_desired_state_sources(payload, "")
        self.assertEqual(
            unchanged["cameras"][0]["config"]["ffmpeg"]["inputs"][0]["path"],
            "rtsp://127.0.0.1:8554/webcam",
        )


if __name__ == "__main__":
    unittest.main()
