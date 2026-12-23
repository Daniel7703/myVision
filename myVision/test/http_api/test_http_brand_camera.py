"""HTTP tests for the brand camera admin APIs and the config redaction."""

import copy
import io
import json
import logging
import os
import tempfile
import unittest
from unittest.mock import patch

import ruamel.yaml

from myVision.brand_camera.errors import (
    BrandCameraError,
    BrandCameraFailure,
    provider_error,
)
from myVision.brand_camera.providers.base import (
    BrandAccountCredentials,
    BrandDevice,
    BrandStream,
)
from myVision.brand_camera.state import BrandCameraBinding, BrandCameraStateStore
from myVision.const import REDACTED_CREDENTIAL_SENTINEL
from myVision.models import Event, Recordings, ReviewSegment, User
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

USERNAME = "brand-operator"
PASSWORD = "s3cr3t-pass"
HOST = "10.0.0.9"
SOURCE = f"rtsp://{USERNAME}:{PASSWORD}@{HOST}:554/h264Preview_01_main"
OFFICE_SOURCE = f"rtsp://{USERNAME}:{PASSWORD}@10.0.0.11:554/h264Preview_02_main"
VIEWER = {"remote-user": "viewer", "remote-role": "viewer"}

DESK_CAMERA = {
    "enabled": True,
    "ffmpeg": {
        "inputs": [
            {
                "path": "rtsp://127.0.0.1:8554/desk",
                "input_args": "preset-rtsp-restream",
                "roles": ["detect", "record"],
            }
        ]
    },
    "detect": {"enabled": True, "width": 2560, "height": 1440, "fps": 5},
    "record": {"enabled": True},
    "live": {"streams": {"Stream 1": "desk"}},
}

BASE_CONFIG = {
    "mqtt": {"host": "mqtt"},
    "models": [{"devices": ["cpu"], "labelmap_path": "labelmap.txt"}],
    "cameras": {
        "front_door": {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        },
        "desk": copy.deepcopy(DESK_CAMERA),
    },
    "go2rtc": {"streams": {"desk": SOURCE}},
    "brand_cameras": {
        "accounts": {
            "home": {
                "provider": "reolink",
                "host": HOST,
                "username": USERNAME,
                "password": PASSWORD,
            },
            "office": {
                "provider": "reolink",
                "host": "10.0.0.10",
                "username": USERNAME,
                "password": PASSWORD,
            },
        }
    },
}


def _shared_config() -> dict:
    """Return the base configuration with a second camera on the desk stream."""
    config = copy.deepcopy(BASE_CONFIG)
    shared = copy.deepcopy(DESK_CAMERA)
    shared["live"] = {"streams": {"Stream 1": "desk"}}
    config["cameras"]["desk_copy"] = shared

    return config


class _StubAdapter:
    """Adapter that answers from the test instead of from a device."""

    provider_id = "reolink"

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.errors: dict[str, BrandCameraError] = {}
        self.sources: dict[tuple[str, str], str] = {}
        self.empty_accounts: set[str] = set()

    def discover(self, account: BrandAccountCredentials) -> list[BrandDevice]:
        self.calls.append((account.account_id, "*"))
        error = self.errors.get(account.account_id)

        if error is not None:
            raise error

        if account.account_id in self.empty_accounts:
            return []

        return [
            BrandDevice(device_id="0", name=f"{account.account_id} 0", online=True),
            BrandDevice(
                device_id="1",
                name=f"{account.account_id} 1",
                online=False,
                available=False,
                constraint_message="The device reports itself offline",
            ),
        ]

    def resolve_stream(
        self, account: BrandAccountCredentials, device_id: str
    ) -> BrandStream:
        self.calls.append((account.account_id, device_id))
        error = self.errors.get(account.account_id)

        if error is not None:
            raise error

        return BrandStream(
            source=self.sources.get((account.account_id, device_id), SOURCE),
            device_id=device_id,
            device_name=f"{account.account_id} {device_id}",
            codec="h264",
            width=2560,
            height=1440,
        )


class TestBrandCameraApi(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, Recordings, ReviewSegment, User])

        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config_path = os.path.join(self.directory.name, "config.yml")
        self.state = BrandCameraStateStore(
            os.path.join(self.directory.name, "state.json")
        )
        self.adapter = _StubAdapter()
        self.restarts: list[str] = []
        self.restart_error: Exception | None = None

        self._use_config(BASE_CONFIG)
        self.original_raw = self._raw()

        patches = [
            patch("myVision.api.app.find_config_file", return_value=self.config_path),
            patch(
                "myVision.api.config_write.swap_runtime_config",
                side_effect=self._swap,
            ),
            patch("myVision.api.app.sync_transcode_streams", return_value=True),
            patch(
                "myVision.brand_camera.config.get_adapter", return_value=self.adapter
            ),
            patch(
                "myVision.brand_camera.config.restart_go2rtc",
                side_effect=self._restart,
            ),
        ]

        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def tearDown(self):
        self.app.dependency_overrides.clear()
        super().tearDown()

    # helpers

    def _use_config(self, config: dict) -> None:
        self.minimal_config = copy.deepcopy(config)
        self._write_config(config)
        self.app = super().create_app()
        self.app.state.brand_camera_state_store = self.state
        self.client = AuthTestClient(self.app)

    def _swap(self, app, config) -> None:
        app.frigate_config = config

    def _restart(self) -> None:
        self.restarts.append("restart")

        if self.restart_error is not None:
            raise self.restart_error

    def _write_config(self, data) -> None:
        with open(self.config_path, "w") as handle:
            ruamel.yaml.YAML().dump(data, handle)

    def _yaml(self) -> dict:
        with open(self.config_path) as handle:
            return ruamel.yaml.YAML(typ="safe").load(handle)

    def _raw(self) -> str:
        with open(self.config_path) as handle:
            return handle.read()

    def _bind(self, camera: str = "desk", account: str = "home", device_id: str = "0"):
        binding = BrandCameraBinding(
            camera=camera,
            provider="reolink",
            account=account,
            device_id=device_id,
            device_name=f"{account} {device_id}",
            stream_name=camera,
            created_at=1.0,
            updated_at=1.0,
        )
        self.state.put(binding)

        return binding

    def _records(self) -> list[logging.LogRecord]:
        records: list[logging.LogRecord] = []
        handler = logging.Handler()
        handler.emit = records.append
        root = logging.getLogger()
        previous = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(handler)
        self.addCleanup(root.removeHandler, handler)
        self.addCleanup(root.setLevel, previous)

        return records

    @staticmethod
    def _logged(records: list[logging.LogRecord]) -> str:
        return "\n".join(record.getMessage() for record in records)

    # providers and accounts

    def test_providers_expose_capabilities_constraints_and_interface(self):
        response = self.client.get("/brand_cameras/providers")

        self.assertEqual(response.status_code, 200, response.text)
        providers = response.json()["providers"]
        self.assertEqual([provider["id"] for provider in providers], ["reolink"])
        provider = providers[0]
        self.assertEqual(provider["display_name"], "Reolink")
        self.assertEqual(provider["capabilities"], ["discovery", "live_stream"])
        self.assertEqual(provider["discovery_scope"], "lan")
        self.assertEqual(
            [field["name"] for field in provider["credential_fields"]],
            ["host", "username", "password"],
        )
        self.assertTrue(all(field["secret"] for field in provider["credential_fields"]))
        self.assertEqual(
            provider["interface"]["source"], "vendor_documented_local_interface"
        )
        self.assertTrue(provider["interface"]["documentation"])
        self.assertTrue(provider["interface"]["endpoints"])

        constraints = provider["constraints"]
        for key in (
            "supported_models",
            "required_firmware",
            "network_requirements",
            "capability_gaps",
            "known_limitations",
        ):
            self.assertTrue(constraints[key], key)

        self.assertIn("event_clips", provider["unsupported_capabilities"])
        self.assertIn(
            "event clips", provider["unsupported_capabilities"]["event_clips"]
        )

    def test_accounts_are_listed_with_masked_credentials(self):
        self._bind("desk", "home", "0")

        response = self.client.get("/brand_cameras/accounts")

        self.assertEqual(response.status_code, 200, response.text)
        accounts = {account["id"]: account for account in response.json()["accounts"]}
        self.assertEqual(set(accounts), {"home", "office"})
        self.assertEqual(accounts["home"]["provider"], "reolink")
        self.assertEqual(
            accounts["home"]["credentials"],
            {
                "host": REDACTED_CREDENTIAL_SENTINEL,
                "username": REDACTED_CREDENTIAL_SENTINEL,
                "password": REDACTED_CREDENTIAL_SENTINEL,
            },
        )
        self.assertEqual(accounts["home"]["cameras"], ["desk"])
        self.assertEqual(accounts["office"]["cameras"], [])

        body = json.dumps(response.json())
        self.assertNotIn(PASSWORD, body)
        self.assertNotIn(USERNAME, body)
        self.assertNotIn(HOST, body)

    def test_every_brand_endpoint_requires_an_admin(self):
        calls = [
            ("get", "/brand_cameras/providers", None),
            ("get", "/brand_cameras/accounts", None),
            (
                "put",
                "/brand_cameras/accounts/home",
                {"provider": "reolink", "credentials": {}},
            ),
            ("post", "/brand_cameras/accounts/home/discover", None),
            ("get", "/brand_cameras/cameras", None),
            (
                "post",
                "/brand_cameras/cameras",
                {"name": "porch", "account": "home", "device_id": "0"},
            ),
            ("delete", "/brand_cameras/cameras/desk", None),
            ("post", "/brand_cameras/cameras/desk/refresh", None),
            ("post", "/brand_cameras/cameras/desk/clips", {"clip_id": "1"}),
            (
                "put",
                "/brand_cameras/cameras/desk/binding",
                {"name": "desk", "account": "home", "device_id": "0"},
            ),
        ]

        for method, path, payload in calls:
            kwargs: dict = {"headers": VIEWER}

            if payload is not None:
                kwargs["json"] = payload

            response = getattr(self.client, method)(path, **kwargs)
            self.assertEqual(response.status_code, 403, path)

        self.assertEqual(self.adapter.calls, [])
        self.assertEqual(self.state.all(), {})
        self.assertEqual(self._raw(), self.original_raw)

    # discovery

    def test_discovery_returns_stable_devices_and_bound_cameras(self):
        self._bind("desk", "home", "0")

        response = self.client.post("/brand_cameras/accounts/home/discover")

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["provider"], "reolink")
        self.assertEqual(body["scope"], "lan")
        devices = body["devices"]
        self.assertEqual([device["device_id"] for device in devices], ["0", "1"])
        self.assertEqual(devices[0]["name"], "home 0")
        self.assertTrue(devices[0]["online"])
        self.assertTrue(devices[0]["available"])
        self.assertEqual(devices[0]["bound_camera"], "desk")
        self.assertIsNone(devices[1]["bound_camera"])
        self.assertFalse(devices[1]["available"])
        self.assertEqual(
            devices[1]["constraint_message"], "The device reports itself offline"
        )

    def test_discovery_classifies_failures_without_credentials(self):
        cases = [
            (
                BrandCameraError(
                    BrandCameraFailure.authentication_failed,
                    "The Reolink device rejected the account credentials",
                ),
                400,
                "authentication_failed",
            ),
            (
                provider_error(
                    BrandCameraFailure.network_unreachable,
                    f"The Reolink device could not be reached for Login: read timed "
                    f"out for {SOURCE}",
                    secrets=(USERNAME, PASSWORD),
                    provider="reolink",
                    account="home",
                ),
                504,
                "network_unreachable",
            ),
            (
                BrandCameraError(
                    BrandCameraFailure.constraint_unmet,
                    "Device 'home 0' does not expose a documented main stream encoding",
                ),
                409,
                "constraint_unmet",
            ),
            (
                BrandCameraError(
                    BrandCameraFailure.interface_unavailable,
                    "The Reolink device answered HTTP 500 for GetDevInfo",
                ),
                502,
                "interface_unavailable",
            ),
        ]

        records = self._records()

        for error, status, code in cases:
            with self.subTest(code=code):
                self.adapter.errors["home"] = error
                response = self.client.post("/brand_cameras/accounts/home/discover")

                self.assertEqual(response.status_code, status, response.text)
                payload = response.json()
                self.assertFalse(payload["success"])
                self.assertEqual(payload["code"], code)
                self.assertTrue(payload["message"])
                body = json.dumps(payload)
                self.assertNotIn(PASSWORD, body)
                self.assertNotIn(USERNAME, body)

        logged = self._logged(records)
        self.assertNotIn(PASSWORD, logged)
        self.assertNotIn(USERNAME, logged)
        self.assertNotIn(SOURCE, logged)

    def test_discovery_reports_an_account_without_devices(self):
        self.adapter.empty_accounts.add("home")

        response = self.client.post("/brand_cameras/accounts/home/discover")

        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(response.json()["code"], "no_devices")

    def test_discovery_refuses_an_unknown_account(self):
        response = self.client.post("/brand_cameras/accounts/missing/discover")

        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(response.json()["code"], "unknown_account")
        self.assertEqual(self.adapter.calls, [])

    def test_discovery_refuses_a_provider_without_the_capability(self):
        with patch(
            "myVision.brand_camera.config.unsupported_capability_reason",
            return_value="Reolink does not support camera discovery",
        ):
            response = self.client.post("/brand_cameras/accounts/home/discover")

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["code"], "capability_unsupported")
        self.assertEqual(self.adapter.calls, [])

    # account saving

    def test_saving_an_account_masks_the_response_and_refreshes_cameras(self):
        self._bind("desk", "home", "0")
        records = self._records()

        response = self.client.put(
            "/brand_cameras/accounts/home",
            json={
                "provider": "reolink",
                "credentials": {
                    "host": REDACTED_CREDENTIAL_SENTINEL,
                    "username": REDACTED_CREDENTIAL_SENTINEL,
                    "password": "rotated-pass",
                },
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["account"]["id"], "home")
        self.assertEqual(
            body["account"]["credentials"]["password"], REDACTED_CREDENTIAL_SENTINEL
        )
        self.assertEqual(body["refreshed_cameras"], ["desk"])
        self.assertEqual(body["failed_cameras"], [])
        self.assertNotIn("rotated-pass", json.dumps(body))
        self.assertNotIn(PASSWORD, json.dumps(body))
        self.assertEqual(
            self._yaml()["brand_cameras"]["accounts"]["home"]["password"],
            "rotated-pass",
        )
        self.assertNotIn(PASSWORD, self._logged(records))
        self.assertNotIn("rotated-pass", self._logged(records))

    def test_a_failed_refresh_after_an_account_change_is_reported_and_logged(self):
        self._bind("desk", "home", "0")
        self.adapter.errors["home"] = provider_error(
            BrandCameraFailure.network_unreachable,
            f"The Reolink device could not be reached for Login: read timed out "
            f"for {SOURCE}",
            secrets=(USERNAME, PASSWORD),
            provider="reolink",
            account="home",
        )
        records = self._records()

        response = self.client.put(
            "/brand_cameras/accounts/home",
            json={
                "provider": "reolink",
                "credentials": {
                    "host": REDACTED_CREDENTIAL_SENTINEL,
                    "username": REDACTED_CREDENTIAL_SENTINEL,
                    "password": REDACTED_CREDENTIAL_SENTINEL,
                },
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["refreshed_cameras"], [])
        self.assertEqual(
            [failed["camera"] for failed in body["failed_cameras"]], ["desk"]
        )
        self.assertEqual(body["failed_cameras"][0]["code"], "network_unreachable")
        self.assertNotIn(PASSWORD, json.dumps(body))
        self.assertNotIn(USERNAME, json.dumps(body))
        self.assertNotIn(PASSWORD, self._logged(records))
        self.assertNotIn(USERNAME, self._logged(records))

    def test_saving_an_account_refuses_an_undeclared_field(self):
        response = self.client.put(
            "/brand_cameras/accounts/home",
            json={
                "provider": "reolink",
                "credentials": {"host": HOST, "token": "abc"},
            },
        )

        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json()["code"], "invalid_request")
        self.assertNotIn("token", self._yaml()["brand_cameras"]["accounts"]["home"])

    def test_saving_an_account_refuses_an_unregistered_provider(self):
        response = self.client.put(
            "/brand_cameras/accounts/home",
            json={"provider": "other", "credentials": {"host": HOST}},
        )

        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json()["code"], "unknown_provider")

    # camera lifecycle

    def test_create_returns_the_binding_and_writes_the_camera(self):
        response = self.client.post(
            "/brand_cameras/cameras",
            json={"name": "porch", "account": "home", "device_id": "0"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertTrue(body["restart_required"])
        self.assertTrue(body["go2rtc_restarted"])
        self.assertEqual(body["camera"]["camera"], "porch")
        self.assertEqual(body["camera"]["provider"], "reolink")
        self.assertEqual(body["camera"]["account"], "home")
        self.assertEqual(body["camera"]["device_id"], "0")
        self.assertEqual(body["camera"]["stream_name"], "porch")
        self.assertIsNone(body["camera"]["last_error"])

        data = self._yaml()
        self.assertEqual(data["go2rtc"]["streams"]["porch"], SOURCE)
        self.assertEqual(
            data["cameras"]["porch"]["ffmpeg"]["inputs"][0]["path"],
            "rtsp://127.0.0.1:8554/porch",
        )
        self.assertIsNotNone(self.state.get("porch"))
        self.assertEqual(self.restarts, ["restart"])

    def test_create_reports_a_name_conflict(self):
        response = self.client.post(
            "/brand_cameras/cameras",
            json={"name": "desk", "account": "home", "device_id": "0"},
        )

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["code"], "name_conflict")
        self.assertEqual(self.state.all(), {})
        self.assertEqual(self.restarts, [])

    def test_create_reports_an_unknown_account(self):
        response = self.client.post(
            "/brand_cameras/cameras",
            json={"name": "porch", "account": "missing", "device_id": "0"},
        )

        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(response.json()["code"], "unknown_account")
        self.assertNotIn("porch", self._yaml()["cameras"])

    def test_cameras_are_listed_from_the_state(self):
        self._bind("desk", "home", "0")

        response = self.client.get("/brand_cameras/cameras")

        self.assertEqual(response.status_code, 200, response.text)
        cameras = response.json()["cameras"]
        self.assertEqual([camera["camera"] for camera in cameras], ["desk"])
        self.assertEqual(cameras[0]["device_name"], "home 0")

    def test_delete_removes_camera_stream_and_binding(self):
        self._bind("desk", "home", "0")

        response = self.client.delete("/brand_cameras/cameras/desk")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["success"])
        data = self._yaml()
        self.assertNotIn("desk", data["cameras"])
        self.assertNotIn("desk", data["go2rtc"]["streams"])
        self.assertIsNone(self.state.get("desk"))
        self.assertIn("front_door", data["cameras"])

    def test_delete_reports_an_unknown_camera(self):
        response = self.client.delete("/brand_cameras/cameras/front_door")

        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(response.json()["code"], "unknown_camera")
        self.assertEqual(self.restarts, [])

    def test_refresh_reports_a_provider_failure_on_the_camera_only(self):
        self._bind("desk", "home", "0")
        self.adapter.errors["home"] = BrandCameraError(
            BrandCameraFailure.authentication_failed,
            "The Reolink device rejected the account credentials",
        )

        response = self.client.post("/brand_cameras/cameras/desk/refresh")

        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json()["code"], "authentication_failed")
        failed = self.state.get("desk")
        self.assertEqual(failed.last_error_code, "authentication_failed")
        self.assertEqual(self._yaml()["go2rtc"]["streams"]["desk"], SOURCE)
        self.assertEqual(self.restarts, [])

    def test_binding_change_rebinds_the_camera(self):
        self._bind("desk", "home", "0")
        self.adapter.sources[("office", "1")] = OFFICE_SOURCE

        response = self.client.put(
            "/brand_cameras/cameras/desk/binding",
            json={"name": "desk", "account": "office", "device_id": "1"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertTrue(body["go2rtc_restarted"])
        self.assertEqual(body["camera"]["account"], "office")
        self.assertEqual(body["camera"]["device_id"], "1")
        self.assertEqual(self._yaml()["go2rtc"]["streams"]["desk"], OFFICE_SOURCE)
        self.assertEqual(self.state.get("desk").account, "office")
        self.assertEqual(
            self._yaml()["cameras"]["desk"]["ffmpeg"]["inputs"][0]["roles"],
            ["detect", "record"],
        )

    def test_binding_change_reports_a_shared_stream(self):
        self._use_config(_shared_config())
        self._bind("desk", "home", "0")

        response = self.client.put(
            "/brand_cameras/cameras/desk/binding",
            json={"name": "desk", "account": "office", "device_id": "1"},
        )

        self.assertEqual(response.status_code, 409, response.text)
        body = response.json()
        self.assertEqual(body["code"], "shared_stream")
        self.assertEqual(body["cameras"], ["desk", "desk_copy"])
        self.assertEqual(self.state.get("desk").account, "home")
        self.assertEqual(self.restarts, [])

    def test_binding_change_reports_an_unknown_account(self):
        self._bind("desk", "home", "0")

        response = self.client.put(
            "/brand_cameras/cameras/desk/binding",
            json={"name": "desk", "account": "missing", "device_id": "0"},
        )

        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(response.json()["code"], "unknown_account")
        self.assertEqual(self.state.get("desk").account, "home")

    # config redaction

    def test_config_response_masks_brand_credentials(self):
        response = self.client.get("/config")

        self.assertEqual(response.status_code, 200, response.text)
        accounts = response.json()["brand_cameras"]["accounts"]
        self.assertEqual(
            accounts["home"],
            {
                "provider": "reolink",
                "host": REDACTED_CREDENTIAL_SENTINEL,
                "username": REDACTED_CREDENTIAL_SENTINEL,
                "password": REDACTED_CREDENTIAL_SENTINEL,
            },
        )
        self.assertNotIn(PASSWORD, response.text)
        self.assertNotIn(USERNAME, response.text)

    def test_config_response_drops_brand_accounts_for_non_admins(self):
        response = self.client.get("/config", headers=VIEWER)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("brand_cameras", response.json())
        self.assertNotIn(PASSWORD, response.text)

    def test_config_raw_redacts_brand_credentials_and_brand_streams(self):
        self._bind("desk", "home", "0")

        response = self.client.get("/config/raw")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(PASSWORD, response.text)
        self.assertNotIn(USERNAME, response.text)
        self.assertIn(REDACTED_CREDENTIAL_SENTINEL, response.text)
        self.assertIn("rtsp://*:*@", response.text)

    def test_config_raw_requires_an_admin(self):
        response = self.client.get("/config/raw", headers=VIEWER)

        self.assertEqual(response.status_code, 403, response.text)

    def test_config_save_restores_masked_credentials_and_brand_streams(self):
        self._bind("desk", "home", "0")
        redacted = self.client.get("/config/raw")
        self.assertEqual(redacted.status_code, 200, redacted.text)
        submitted = redacted.json()

        response = self.client.post(
            "/config/save?save_option=saveonly",
            content=submitted,
            headers={"content-type": "text/plain"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["success"])
        saved = self._yaml()
        self.assertEqual(
            saved["brand_cameras"]["accounts"]["home"],
            {
                "provider": "reolink",
                "host": HOST,
                "username": USERNAME,
                "password": PASSWORD,
            },
        )
        self.assertEqual(
            saved["brand_cameras"]["accounts"]["office"]["password"], PASSWORD
        )
        self.assertEqual(saved["go2rtc"]["streams"]["desk"], SOURCE)
        self.assertNotIn(REDACTED_CREDENTIAL_SENTINEL, self._raw())

    def test_config_save_refuses_a_mask_without_a_saved_value(self):
        self._bind("desk", "home", "0")
        redacted = self.client.get("/config/raw")
        self.assertEqual(redacted.status_code, 200, redacted.text)

        yaml = ruamel.yaml.YAML()
        data = yaml.load(redacted.json())
        data["brand_cameras"]["accounts"]["garage"] = {
            "provider": "reolink",
            "host": "10.0.0.20",
            "username": USERNAME,
            "password": REDACTED_CREDENTIAL_SENTINEL,
        }
        buffer = io.StringIO()
        yaml.dump(data, buffer)

        response = self.client.post(
            "/config/save?save_option=saveonly",
            content=buffer.getvalue(),
            headers={"content-type": "text/plain"},
        )

        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("garage", response.json()["message"])
        self.assertEqual(self._raw(), self.original_raw)


if __name__ == "__main__":
    unittest.main(verbosity=2)
