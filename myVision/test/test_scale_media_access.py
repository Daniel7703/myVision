"""Tests for signed direct edge media access and controlled gateway access."""

from __future__ import annotations

import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from pydantic import ValidationError

from myVision.config.scale import (
    DeploymentMediaAccessConfig,
    MediaAccessModeEnum,
)
from myVision.scale.edge_agent import EdgeAgent
from myVision.scale.local_media import LocalMediaServer, LocalSnapshotStore
from myVision.scale.media import (
    MediaLocation,
)
from myVision.scale.media_access import (
    ControlledMediaGateway,
    InvalidMediaAccessError,
    MediaAccessMode,
    MediaGatewayUnavailableError,
    MediaSignatureError,
    MediaSignatureExpiredError,
    SignedMediaAccessAdapter,
    TunnelGatewayAccessAdapter,
    build_media_access_adapter,
    build_signed_media_url,
    sign_media_access,
    verify_gateway_media_query,
    verify_signed_media_query,
)
from myVision.scale.media_index import CameraAccessPolicy, SqliteMediaLocator
from myVision.scale.recording import (
    LocalSegmentIndex,
    RecordingWriter,
)
from myVision.test.test_scale_local_media import _AllowListPolicy, _header, _request


def _fixture(directory: str, *, clock: list[float] | None = None):
    root = Path(directory)
    current = clock if clock is not None else [100.0]
    recordings_root = root / "recordings"
    writer = RecordingWriter(
        "edge-a",
        epoch=1,
        root_dir=recordings_root,
        segment_seconds=10.0,
        clock=lambda: current[0],
    )
    segment = writer.append_chunk(
        "front",
        b"recording-bytes",
        timestamp=100.0,
        duration=1.0,
        frame_id=1,
    )
    writer.seal_segment("front", end_time=101.0)
    writer.close()
    segments = LocalSegmentIndex(recordings_root / "segment-index.sqlite3")
    snapshots = LocalSnapshotStore(root / "snapshots", clock=lambda: current[0])
    snapshot = snapshots.save_snapshot(
        "front",
        b"snapshot-bytes",
        snapshot_id="snap-1",
        event_id="evt-1",
        created_at=100.0,
        expires_at=200.0,
    )
    expired_snapshot = snapshots.save_snapshot(
        "front",
        b"expired-bytes",
        snapshot_id="snap-expired",
        event_id="evt-2",
        created_at=100.0,
        expires_at=100.0,
    )
    policy = _AllowListPolicy({"viewer"})
    server = LocalMediaServer(
        "edge-a",
        segments=segments,
        recordings_root=recordings_root,
        snapshots=snapshots,
        access_policy=policy,
        clock=lambda: current[0],
        signing_key="edge-secret",
    )
    return (
        current,
        writer,
        segment,
        segments,
        snapshots,
        snapshot,
        expired_snapshot,
        policy,
        server,
    )


class TestMediaAccessSigning(unittest.TestCase):
    def test_signed_query_validation(self) -> None:
        path = "/media/recordings/seg-1"
        signature = sign_media_access("secret", path, "viewer", 160.0)
        query = {
            "subject": ["viewer"],
            "expires": ["160"],
            "signature": [signature],
        }
        verified = verify_signed_media_query("secret", path, query, now=100.0)
        self.assertEqual(verified.subject, "viewer")
        self.assertEqual(verified.expires_at, 160.0)

        with self.assertRaises(MediaSignatureError):
            verify_signed_media_query(
                "secret",
                path,
                {
                    "subject": ["viewer"],
                    "expires": ["160"],
                    "signature": ["0" * 64],
                },
                now=100.0,
            )
        with self.assertRaises(MediaSignatureError):
            verify_signed_media_query(
                "secret",
                path,
                {
                    "subject": ["viewer"],
                    "expires": ["160"],
                    "signature": [signature, signature],
                },
                now=100.0,
            )
        with self.assertRaises(MediaSignatureError):
            verify_signed_media_query("secret", path, {}, now=100.0)

        location = MediaLocation(
            media_id="recording:seg-1",
            event_id="evt-1",
            camera_id="front",
            kind="recording",
            node_id="edge-a",
            uri="http://edge-a.local/media/recordings/seg-1",
        )
        url = build_signed_media_url(
            location,
            "viewer",
            160.0,
            signing_key="secret",
            public_base_url="https://edge.example",
        )
        self.assertTrue(url.startswith("https://edge.example/media/recordings/seg-1?"))
        parsed = urllib.parse.urlsplit(url)
        query_lists = urllib.parse.parse_qs(parsed.query)
        verified = verify_signed_media_query(
            "secret", parsed.path, query_lists, now=100.0
        )
        self.assertEqual(verified.subject, "viewer")

        with self.assertRaises(InvalidMediaAccessError):
            SignedMediaAccessAdapter("", public_base_url=None)
        with self.assertRaises(InvalidMediaAccessError):
            SignedMediaAccessAdapter("secret", public_base_url="ftp://edge.example")


class TestDirectSignedMediaAccess(unittest.TestCase):
    def test_direct_signed_playback_and_rejections(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            (
                current,
                _writer,
                segment,
                _segments,
                snapshots,
                snapshot,
                expired_snapshot,
                _policy,
                server,
            ) = _fixture(directory)
            self.addCleanup(snapshots.close)
            with server:
                adapter = SignedMediaAccessAdapter(
                    "edge-secret", public_base_url=server.base_url
                )
                locator = SqliteMediaLocator(
                    ":memory:", clock=lambda: current[0], url_builder=adapter.build_url
                )
                self.addCleanup(locator.close)
                recording_location = server.media_location(
                    "recording", segment.segment_id
                )
                snapshot_location = server.media_location(
                    "snapshot", snapshot.snapshot_id
                )
                expired_location = server.media_location(
                    "snapshot", expired_snapshot.snapshot_id
                )
                locator.put(recording_location)
                locator.put(snapshot_location)
                locator.put(expired_location)
                policy = CameraAccessPolicy(["front"])

                decision = locator.query_playback(
                    recording_location.media_id,
                    "viewer",
                    policy,
                    ttl_seconds=60,
                    now=100.0,
                )
                self.assertTrue(decision.authorized)
                self.assertIsNotNone(decision.grant)
                assert decision.grant is not None
                self.assertIn("signature=", decision.grant.url)
                self.assertIn("expires=160", decision.grant.url)
                self.assertIn("subject=viewer", decision.grant.url)

                status, headers, body = _request(decision.grant.url)
                self.assertEqual(status, 200)
                self.assertEqual(body, b"recording-bytes")
                self.assertEqual(_header(headers, "Content-Type"), "video/mp4")
                status, _headers, body = _request(decision.grant.url, method="HEAD")
                self.assertEqual(status, 200)
                self.assertEqual(body, b"")

                status, _headers, _body = _request(recording_location.uri)
                self.assertEqual(status, 403)
                tampered = decision.grant.url.replace("signature=", "signature=0", 1)
                status, _headers, _body = _request(tampered)
                self.assertEqual(status, 403)

                snapshot_decision = locator.query_playback(
                    snapshot_location.media_id,
                    "viewer",
                    policy,
                    ttl_seconds=60,
                    now=100.0,
                )
                assert snapshot_decision.grant is not None
                status, _headers, body = _request(snapshot_decision.grant.url)
                self.assertEqual(status, 200)
                self.assertEqual(body, b"snapshot-bytes")

                expired_decision = locator.query_playback(
                    expired_location.media_id,
                    "viewer",
                    policy,
                    ttl_seconds=60,
                    now=100.0,
                )
                self.assertEqual(expired_decision.status, "unavailable")
                self.assertEqual(expired_decision.reason, "expired")
                self.assertIsNone(expired_decision.grant)
                stale_url = adapter.build_url(expired_location, "viewer", 160.0)
                status, _headers, body = _request(stale_url)
                self.assertEqual(status, 410)
                self.assertEqual(json.loads(body)["message"], "expired")

                denied_decision = locator.query_playback(
                    recording_location.media_id,
                    "intruder",
                    CameraAccessPolicy(["front"]),
                    now=100.0,
                )
                self.assertTrue(denied_decision.authorized)
                assert denied_decision.grant is not None
                status, _headers, _body = _request(denied_decision.grant.url)
                self.assertEqual(status, 403)

                current[0] = 200.0
                status, _headers, _body = _request(decision.grant.url)
                self.assertEqual(status, 403)


class TestTunnelGatewayMediaAccess(unittest.TestCase):
    def _register_edge_tunnel(
        self, gateway: ControlledMediaGateway, server: LocalMediaServer
    ) -> None:
        def fetch(kind: str, local_media_id: str, subject: str) -> tuple[bytes, str]:
            path, content_type = server.resolve_media(
                kind, local_media_id, subject=subject
            )
            return path.read_bytes(), content_type

        gateway.register_tunnel("edge-a", fetch)

    def test_gateway_playback_from_edge_tunnel(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            (
                current,
                _writer,
                segment,
                _segments,
                snapshots,
                snapshot,
                expired_snapshot,
                _policy,
                server,
            ) = _fixture(directory)
            self.addCleanup(snapshots.close)
            gateway = ControlledMediaGateway("gw-secret", clock=lambda: current[0])
            self.addCleanup(gateway.close)
            with server, gateway:
                self._register_edge_tunnel(gateway, server)
                adapter = TunnelGatewayAccessAdapter(
                    gateway.base_url + "/media-gateway", "gw-secret"
                )
                locator = SqliteMediaLocator(
                    ":memory:", clock=lambda: current[0], url_builder=adapter.build_url
                )
                self.addCleanup(locator.close)
                recording_location = server.media_location(
                    "recording", segment.segment_id
                )
                snapshot_location = server.media_location(
                    "snapshot", snapshot.snapshot_id
                )
                expired_location = server.media_location(
                    "snapshot", expired_snapshot.snapshot_id
                )
                missing_location = MediaLocation(
                    media_id="recording:missing",
                    event_id="evt-missing",
                    camera_id="front",
                    kind="recording",
                    node_id="edge-a",
                    uri="http://edge-a.local/media/recordings/missing",
                )
                for location in (
                    recording_location,
                    snapshot_location,
                    expired_location,
                    missing_location,
                ):
                    locator.put(location)
                policy = CameraAccessPolicy(["front"])

                decision = locator.query_playback(
                    recording_location.media_id,
                    "viewer",
                    policy,
                    ttl_seconds=60,
                    now=100.0,
                )
                self.assertTrue(decision.authorized)
                assert decision.grant is not None
                self.assertTrue(decision.grant.url.startswith(gateway.base_url))
                self.assertIn("/media-gateway?", decision.grant.url)
                self.assertIn("node_id=edge-a", decision.grant.url)
                self.assertIn("signature=", decision.grant.url)

                status, headers, body = _request(decision.grant.url)
                self.assertEqual(status, 200)
                self.assertEqual(body, b"recording-bytes")
                self.assertEqual(_header(headers, "Content-Type"), "video/mp4")
                status, _headers, body = _request(decision.grant.url, method="HEAD")
                self.assertEqual(status, 200)
                self.assertEqual(body, b"")

                snapshot_decision = locator.query_playback(
                    snapshot_location.media_id,
                    "viewer",
                    policy,
                    ttl_seconds=60,
                    now=100.0,
                )
                assert snapshot_decision.grant is not None
                status, _headers, body = _request(snapshot_decision.grant.url)
                self.assertEqual(status, 200)
                self.assertEqual(body, b"snapshot-bytes")

                expired_decision = locator.query_playback(
                    expired_location.media_id,
                    "viewer",
                    policy,
                    ttl_seconds=60,
                    now=100.0,
                )
                self.assertEqual(expired_decision.status, "unavailable")
                self.assertEqual(expired_decision.reason, "expired")
                self.assertIsNone(expired_decision.grant)
                stale_url = adapter.build_url(expired_location, "viewer", 160.0)
                status, _headers, body = _request(stale_url)
                self.assertEqual(status, 410)
                self.assertEqual(json.loads(body)["error"], "unavailable")

                missing_decision = locator.query_playback(
                    missing_location.media_id,
                    "viewer",
                    policy,
                    ttl_seconds=60,
                    now=100.0,
                )
                assert missing_decision.grant is not None
                status, _headers, body = _request(missing_decision.grant.url)
                self.assertEqual(status, 404)
                self.assertEqual(json.loads(body)["error"], "not_found")

                invalid = _request(gateway.base_url + "/media-gateway?foo=bar")
                self.assertEqual(invalid[0], 403)

                tampered = decision.grant.url.replace("signature=", "signature=0", 1)
                status, _headers, _body = _request(tampered)
                self.assertEqual(status, 403)

                denied_decision = locator.query_playback(
                    recording_location.media_id,
                    "intruder",
                    policy,
                    now=100.0,
                )
                assert denied_decision.grant is not None
                status, _headers, _body = _request(denied_decision.grant.url)
                self.assertEqual(status, 403)

                current[0] = 200.0
                status, _headers, _body = _request(decision.grant.url)
                self.assertEqual(status, 403)

                gateway.unregister_tunnel("edge-a")
                with self.assertRaises(MediaGatewayUnavailableError):
                    gateway.resolve_query(
                        urllib.parse.parse_qs(
                            urllib.parse.urlsplit(
                                adapter.build_url(recording_location, "viewer", 300.0)
                            ).query
                        )
                    )
                current[0] = 100.0
                offline_url = adapter.build_url(recording_location, "viewer", 160.0)
                status, _headers, body = _request(offline_url)
                self.assertEqual(status, 503)
                self.assertEqual(json.loads(body)["error"], "node_unavailable")

    def test_gateway_signature_validation(self) -> None:
        location = MediaLocation(
            media_id="snapshot:snap-1",
            event_id="evt-1",
            camera_id="front",
            kind="snapshot",
            node_id="edge-a",
            uri="http://edge-a.local/media/snapshots/snap-1",
        )
        adapter = TunnelGatewayAccessAdapter(
            "https://gateway.example/media-gateway", "gw-secret"
        )
        url = adapter.build_url(location, "viewer", 160.0)
        parsed = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parsed.query)
        verified = verify_gateway_media_query("gw-secret", query, now=100.0)
        self.assertEqual(verified.node_id, "edge-a")
        self.assertEqual(verified.media_id, "snapshot:snap-1")
        self.assertEqual(verified.kind, "snapshot")
        self.assertEqual(verified.local_media_id, "snap-1")
        self.assertEqual(verified.subject, "viewer")
        self.assertEqual(verified.expires_at, 160.0)
        with self.assertRaises(MediaSignatureError):
            verify_gateway_media_query("wrong", query, now=100.0)
        with self.assertRaises(MediaSignatureExpiredError):
            verify_gateway_media_query("gw-secret", query, now=200.0)


class TestMediaAccessConfiguration(unittest.TestCase):
    def test_modes_and_adapter_selection(self) -> None:
        default = DeploymentMediaAccessConfig()
        self.assertEqual(default.mode, MediaAccessModeEnum.direct_signed)
        self.assertIsNone(default.signing_key)
        self.assertIsNone(default.public_base_url)
        self.assertIsNone(default.gateway_url)
        self.assertIsNone(default.gateway_token)
        self.assertEqual(default.grant_ttl_seconds, 300)
        self.assertIsNone(build_media_access_adapter(default.mode))

        direct = build_media_access_adapter(
            MediaAccessMode.direct_signed,
            signing_key="secret",
            public_base_url="https://edge.example",
        )
        self.assertIsInstance(direct, SignedMediaAccessAdapter)
        assert direct is not None
        self.assertEqual(direct.mode, MediaAccessMode.direct_signed)

        tunnel = build_media_access_adapter(
            "tunnel-gateway",
            gateway_url="https://gateway.example/media-gateway",
            gateway_token="gw-secret",
        )
        self.assertIsInstance(tunnel, TunnelGatewayAccessAdapter)
        assert tunnel is not None
        self.assertEqual(tunnel.mode, MediaAccessMode.tunnel_gateway)

        with self.assertRaises(InvalidMediaAccessError):
            build_media_access_adapter(
                MediaAccessMode.tunnel_gateway,
                gateway_url="",
                gateway_token="gw-secret",
            )
        with self.assertRaises(InvalidMediaAccessError):
            build_media_access_adapter(
                MediaAccessMode.tunnel_gateway,
                gateway_url="https://gateway.example",
            )
        with self.assertRaises(InvalidMediaAccessError):
            build_media_access_adapter("invalid")

        configured = DeploymentMediaAccessConfig.model_validate(
            {
                "mode": "tunnel-gateway",
                "gateway_url": "https://gateway.example/media-gateway",
                "gateway_token": "gw-secret",
            }
        )
        self.assertEqual(configured.mode, MediaAccessModeEnum.tunnel_gateway)
        with self.assertRaises(ValidationError):
            DeploymentMediaAccessConfig.model_validate({"mode": "tunnel-gateway"})
        with self.assertRaises(ValidationError):
            DeploymentMediaAccessConfig.model_validate({"grant_ttl_seconds": 0})

    def test_edge_agent_forwards_media_signing_key(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = EdgeAgent(
                "edge-a",
                "site-a",
                Path(directory),
                media_port=0,
                media_signing_key="edge-secret",
            )
            agent.start()
            self.addCleanup(agent.close)
            self.assertEqual(agent.media_server.signing_key, b"edge-secret")


if __name__ == "__main__":
    unittest.main()
