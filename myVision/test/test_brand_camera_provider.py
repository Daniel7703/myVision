"""Tests for the first brand camera provider adapter."""

import json
import logging
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import requests

from myVision.brand_camera.errors import BrandCameraError, BrandCameraFailure
from myVision.brand_camera.providers import get_adapter
from myVision.brand_camera.providers.base import BrandAccountCredentials
from myVision.brand_camera.providers.reolink import ReolinkAdapter
from myVision.brand_camera.registry import (
    BrandCapability,
    InterfaceSource,
    require_provider,
)

PASSWORD = "s3cr3t-pass"
USERNAME = "admin"


class _RecordingSession(requests.Session):
    """Session that records every call so the test can assert on the requests."""

    def __init__(self):
        super().__init__()
        self.calls: list[tuple[str, dict]] = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return super().post(url, **kwargs)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # noqa: D102 - silence the server
        return

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler API
        state = self.server.state
        command = parse_qs(urlsplit(self.path).query).get("cmd", [""])[0]
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        self.server.commands.append(command)

        if state["delay"]:
            threading.Event().wait(state["delay"])

        try:
            self._respond(command, state)
        except (BrokenPipeError, ConnectionResetError):
            # the client gave up, which is exactly what the timeout test wants
            pass

    def _respond(self, command: str, state: dict) -> None:
        status = state["http_status"].get(command)
        if status is not None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if state["raw_body"] is not None:
            payload = state["raw_body"].encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        body = json.dumps(
            [
                {
                    "cmd": command,
                    "code": state["codes"].get(command, 0),
                    "value": state["values"].get(command, {}),
                }
            ]
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _Device:
    """A loopback stand in for a Reolink device that answers the CGI commands."""

    def __init__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.state = {
            "delay": 0.0,
            "http_status": {},
            "codes": {},
            "values": {
                "Login": {"Token": {"name": "token-value", "leaseTime": 3600}},
                "GetDevInfo": {"DevInfo": {"name": "NVR", "channelNum": 2}},
                "GetChannelStatus": {
                    "status": [
                        {"channel": 0, "online": 1, "name": "Front"},
                        {"channel": 1, "online": 0, "name": "Back"},
                    ]
                },
                "GetEnc": {
                    "Enc": {
                        "mainStream": {"vType": "h264", "width": 2560, "height": 1440}
                    }
                },
            },
            "raw_body": None,
        }
        self.server.commands = []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def host(self) -> str:
        host, port = self.server.server_address[:2]
        return f"{host}:{port}"

    @property
    def state(self) -> dict:
        return self.server.state

    @property
    def commands(self) -> list[str]:
        return self.server.commands

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class _LogCapture:
    """Collect every log record of the brand camera package."""

    def __init__(self):
        self.records: list[str] = []
        self.handler = logging.Handler()
        self.handler.emit = lambda record: self.records.append(record.getMessage())
        self.logger = logging.getLogger("myVision.brand_camera")

    def __enter__(self):
        self.previous_level = self.logger.level
        self.logger.setLevel(logging.DEBUG)
        self.logger.addHandler(self.handler)
        return self

    def __exit__(self, *args):
        self.logger.removeHandler(self.handler)
        self.logger.setLevel(self.previous_level)


class TestReolinkAdapter(unittest.TestCase):
    def setUp(self):
        self.device = _Device()
        self.addCleanup(self.device.close)
        self.session = _RecordingSession()
        self.adapter = ReolinkAdapter(session=self.session, timeout=2.0)
        self.account = BrandAccountCredentials(
            account_id="home",
            provider="reolink",
            values={
                "host": self.device.host,
                "username": USERNAME,
                "password": PASSWORD,
            },
        )

    def _assert_no_credentials(self, *texts: str) -> None:
        for text in texts:
            self.assertNotIn(PASSWORD, text)
            self.assertNotIn(USERNAME, text)
            self.assertNotIn("token-value", text)

    def test_discovery_returns_stable_ids_names_and_availability(self):
        devices = self.adapter.discover(self.account)

        self.assertEqual([device.device_id for device in devices], ["0", "1"])
        self.assertEqual([device.name for device in devices], ["Front", "Back"])
        self.assertEqual([device.online for device in devices], [True, False])
        self.assertEqual([device.available for device in devices], [True, False])
        self.assertIn("Login", self.device.commands)
        self.assertIn("GetDevInfo", self.device.commands)
        self.assertIn("GetChannelStatus", self.device.commands)

    def test_every_request_carries_a_timeout_and_keeps_credentials_out_of_the_url(
        self,
    ):
        self.adapter.discover(self.account)

        self.assertTrue(self.session.calls)

        for url, kwargs in self.session.calls:
            self.assertEqual(kwargs.get("timeout"), 2.0)
            self.assertNotIn(PASSWORD, url)
            self.assertNotIn(USERNAME, url)

    def test_discovery_falls_back_to_the_channel_count(self):
        self.device.state["http_status"]["GetChannelStatus"] = 500

        devices = self.adapter.discover(self.account)

        self.assertEqual([device.device_id for device in devices], ["0", "1"])
        self.assertEqual([device.name for device in devices], ["NVR 1", "NVR 2"])

    def test_discovery_without_channels_is_not_an_empty_result(self):
        self.device.state["values"]["GetChannelStatus"] = {"status": []}

        with self.assertRaises(BrandCameraError) as raised:
            self.adapter.discover(self.account)

        self.assertEqual(raised.exception.failure, BrandCameraFailure.no_devices)
        self.assertEqual(raised.exception.status_code, 404)

    def test_rejected_credentials_are_classified_and_scrubbed(self):
        self.device.state["codes"]["Login"] = 1
        self.device.state["values"]["Login"] = {
            "error": {"detail": f"wrong password {PASSWORD}"}
        }

        with _LogCapture() as logs, self.assertRaises(BrandCameraError) as raised:
            self.adapter.discover(self.account)

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.authentication_failed
        )
        self.assertEqual(raised.exception.status_code, 400)
        self._assert_no_credentials(raised.exception.message, *logs.records)

    def test_unauthorized_status_is_an_authentication_failure(self):
        self.device.state["http_status"]["Login"] = 401

        with self.assertRaises(BrandCameraError) as raised:
            self.adapter.discover(self.account)

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.authentication_failed
        )

    def test_unreachable_device_is_classified(self):
        self.device.close()
        self.account = BrandAccountCredentials(
            account_id="home",
            provider="reolink",
            values={"host": "127.0.0.1:1", "username": USERNAME, "password": PASSWORD},
        )

        with _LogCapture() as logs, self.assertRaises(BrandCameraError) as raised:
            self.adapter.discover(self.account)

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.network_unreachable
        )
        self.assertEqual(raised.exception.status_code, 504)
        self._assert_no_credentials(raised.exception.message, *logs.records)

    def test_timeout_is_classified(self):
        self.device.state["delay"] = 1.5
        adapter = ReolinkAdapter(session=self.session, timeout=0.2)

        with self.assertRaises(BrandCameraError) as raised:
            adapter.discover(self.account)

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.network_unreachable
        )

    def test_unavailable_interface_is_not_an_empty_result(self):
        self.device.state["http_status"]["GetDevInfo"] = 500

        with self.assertRaises(BrandCameraError) as raised:
            self.adapter.discover(self.account)

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.interface_unavailable
        )

    def test_non_json_answer_is_classified(self):
        self.device.state["raw_body"] = "<html>login</html>"

        with self.assertRaises(BrandCameraError) as raised:
            self.adapter.discover(self.account)

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.interface_unavailable
        )

    def test_stream_uses_the_documented_main_path(self):
        stream = self.adapter.resolve_stream(self.account, "0")

        self.assertEqual(
            stream.source,
            f"rtsp://{USERNAME}:{PASSWORD}@127.0.0.1:554/h264Preview_01_main",
        )
        self.assertEqual(stream.device_id, "0")
        self.assertEqual(stream.device_name, "Front")
        self.assertEqual(stream.codec, "h264")
        self.assertEqual((stream.width, stream.height), (2560, 1440))
        self.assertIsNone(stream.expires_at)

    def test_stream_of_the_second_channel_uses_its_own_path(self):
        stream = self.adapter.resolve_stream(self.account, "1")

        self.assertTrue(stream.source.endswith("/h264Preview_02_main"))

    def test_stream_encodes_credentials_that_need_encoding(self):
        account = BrandAccountCredentials(
            account_id="home",
            provider="reolink",
            values={
                "host": self.device.host,
                "username": "admin user",
                "password": "p@ss/word",
            },
        )

        stream = self.adapter.resolve_stream(account, "0")

        self.assertIn("admin%20user:p%40ss%2Fword@", stream.source)

    def test_unknown_device_is_refused(self):
        with self.assertRaises(BrandCameraError) as raised:
            self.adapter.resolve_stream(self.account, "7")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.invalid_request)
        self.assertIn("not part of this account", raised.exception.message)

    def test_non_numeric_device_is_refused(self):
        with self.assertRaises(BrandCameraError) as raised:
            self.adapter.resolve_stream(self.account, "front")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.invalid_request)

    def test_unsupported_encoding_is_a_constraint_failure(self):
        self.device.state["values"]["GetEnc"] = {
            "Enc": {"mainStream": {"vType": "mjpeg"}}
        }

        with self.assertRaises(BrandCameraError) as raised:
            self.adapter.resolve_stream(self.account, "0")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.constraint_unmet)
        self.assertEqual(raised.exception.status_code, 409)

    def test_event_clips_are_refused_with_a_readable_reason(self):
        for call in (
            lambda: self.adapter.event_clip(self.account, "0", "clip-1"),
            lambda: self.adapter.download_event_clip(
                self.account, "0", "clip-1", "/tmp/never-written.mp4"
            ),
        ):
            with self.assertRaises(BrandCameraError) as raised:
                call()

            self.assertEqual(
                raised.exception.failure, BrandCameraFailure.capability_unsupported
            )
            self.assertIn("Reolink", raised.exception.message)
            self.assertIn("event clips", raised.exception.message)

        self.assertEqual(self.device.commands, [])

    def test_adapter_lookup_follows_the_registry(self):
        adapter = get_adapter("reolink")
        self.assertIsInstance(adapter, ReolinkAdapter)
        self.assertEqual(adapter.provider_id, "reolink")

        with self.assertRaises(BrandCameraError) as raised:
            get_adapter("not-a-brand")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.unknown_provider)

    def test_declared_capabilities_match_the_adapter(self):
        provider = require_provider("reolink")

        self.assertIn(BrandCapability.discovery, provider.capabilities)
        self.assertIn(BrandCapability.live_stream, provider.capabilities)
        self.assertNotIn(BrandCapability.event_clips, provider.capabilities)

    def test_constraints_and_interface_are_readable_text(self):
        provider = require_provider("reolink")
        constraints = provider.constraints

        self.assertEqual(
            provider.interface.source,
            InterfaceSource.vendor_documented_local_interface,
        )
        self.assertTrue(provider.interface.documentation)
        self.assertIn("POST /cgi-bin/api.cgi?cmd=Login", provider.interface.endpoints)
        self.assertTrue(constraints.supported_models)
        self.assertTrue(constraints.required_firmware)
        self.assertTrue(constraints.network_requirements)
        self.assertTrue(constraints.known_limitations)
        self.assertTrue(
            any("event clips" in gap.lower() for gap in constraints.capability_gaps)
        )
        self.assertIsNone(constraints.stream_source_ttl_seconds)

    def test_only_documented_commands_are_called(self):
        self.adapter.resolve_stream(self.account, "0")

        self.assertEqual(
            sorted(set(self.device.commands)),
            ["GetChannelStatus", "GetDevInfo", "GetEnc", "Login"],
        )

    def test_missing_credential_is_refused_before_any_request(self):
        account = BrandAccountCredentials(
            account_id="home",
            provider="reolink",
            values={"host": self.device.host, "username": USERNAME},
        )

        with self.assertRaises(BrandCameraError) as raised:
            self.adapter.discover(account)

        self.assertEqual(raised.exception.failure, BrandCameraFailure.invalid_request)
        self.assertEqual(self.device.commands, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
