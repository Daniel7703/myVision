"""Tests for brand camera creation, removal, rebinding and fault isolation."""

import os
import tempfile
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import ruamel.yaml
from pydantic import BaseModel, ValidationError

from myVision.api.config_write import apply_config_set
from myVision.api.defs.request.app_body import AppConfigSetBody
from myVision.brand_camera.config import (
    SharedStreamError,
    camera_entry,
    change_brand_binding,
    create_brand_camera,
    delete_brand_camera,
    discover_devices,
    refresh_brand_camera,
)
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
from myVision.brand_camera.registry import credential_fields
from myVision.brand_camera.state import BrandCameraBinding, BrandCameraStateStore
from myVision.config import FrigateConfig
from myVision.const import REDACTED_CREDENTIAL_SENTINEL
from myVision.local_camera.config import LocalCameraGo2rtcError

USERNAME = "admin"
PASSWORD = "s3cr3t-pass"
HOST = "10.0.0.9"
SOURCE = f"rtsp://{USERNAME}:{PASSWORD}@{HOST}:554/h264Preview_01_main"

BASE_CONFIG = {
    "mqtt": {"host": "mqtt"},
    "models": [{"devices": ["cpu"], "labelmap_path": "labelmap.txt"}],
    "cameras": {
        "front_door": {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
    },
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


def _validation_error() -> ValidationError:
    """Return a real pydantic validation error for a rejected configuration."""

    class _Model(BaseModel):
        value: int

    try:
        _Model(value="not a number")
    except ValidationError as error:
        return error

    raise AssertionError("pydantic accepted an invalid value")


class _StubAdapter:
    """Adapter that answers from the test instead of from a device."""

    provider_id = "reolink"

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.errors: dict[str, BrandCameraError] = {}
        self.sources: dict[tuple[str, str], str] = {}

    def discover(self, account: BrandAccountCredentials) -> list[BrandDevice]:
        self.calls.append((account.account_id, "*"))
        error = self.errors.get(account.account_id)

        if error is not None:
            raise error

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


class TestBrandCameraConfig(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config_path = os.path.join(self.directory.name, "config.yml")
        self.state = BrandCameraStateStore(
            os.path.join(self.directory.name, "state.json")
        )
        self.adapter = _StubAdapter()
        self.restarts: list[str] = []
        self.restart_error: Exception | None = None

        self._write_config(BASE_CONFIG)
        self.original_raw = self._raw()
        self.request = SimpleNamespace(
            url="http://localhost/config/set",
            app=SimpleNamespace(
                frigate_config=FrigateConfig(**BASE_CONFIG),
                dispatcher=None,
            ),
        )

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

    def _reload_running_config(self) -> None:
        self.request.app.frigate_config = FrigateConfig(**self._yaml())

    def _seed_camera(
        self, name: str = "desk", account: str = "home", device_id: str = "0", **extra
    ) -> BrandCameraBinding:
        """Write a brand camera the way a restart would leave it."""
        data = self._yaml()
        entry = camera_entry(name, 2560, 1440)
        entry.update(extra)
        data.setdefault("cameras", {})[name] = entry
        data.setdefault("go2rtc", {}).setdefault("streams", {})[name] = SOURCE
        self._write_config(data)

        binding = BrandCameraBinding(
            camera=name,
            provider="reolink",
            account=account,
            device_id=device_id,
            device_name=f"{account} {device_id}",
            stream_name=name,
            created_at=1.0,
            updated_at=1.0,
        )
        self.state.put(binding)
        self._reload_running_config()
        return binding

    def _add_stream_consumer(self, name: str, stream_name: str) -> None:
        """Add a second camera that consumes the same go2rtc stream."""
        data = self._yaml()
        data["cameras"][name] = {
            "ffmpeg": {
                "inputs": [
                    {
                        "path": f"rtsp://127.0.0.1:8554/{stream_name}",
                        "input_args": "preset-rtsp-restream",
                        "roles": ["detect"],
                    }
                ]
            },
            "detect": {"enabled": True, "width": 1280, "height": 720, "fps": 5},
        }
        self._write_config(data)
        self._reload_running_config()

    # creation

    def test_create_writes_stream_camera_and_binding(self):
        binding = create_brand_camera(self.request, self.state, "desk", "home", "0")

        data = self._yaml()
        self.assertEqual(data["go2rtc"]["streams"]["desk"], SOURCE)
        camera = data["cameras"]["desk"]
        self.assertEqual(
            camera["ffmpeg"]["inputs"][0]["path"], "rtsp://127.0.0.1:8554/desk"
        )
        self.assertEqual(
            camera["ffmpeg"]["inputs"][0]["input_args"], "preset-rtsp-restream"
        )
        self.assertEqual(camera["ffmpeg"]["inputs"][0]["roles"], ["detect", "record"])
        self.assertEqual(
            camera["detect"],
            {"enabled": True, "width": 2560, "height": 1440, "fps": 5},
        )
        self.assertTrue(camera["record"]["enabled"])
        self.assertEqual(camera["live"]["streams"], {"Stream 1": "desk"})

        self.assertEqual(binding.camera, "desk")
        self.assertEqual(binding.provider, "reolink")
        self.assertEqual(binding.account, "home")
        self.assertEqual(binding.device_id, "0")
        self.assertEqual(binding.device_name, "home 0")
        self.assertEqual(binding.stream_name, "desk")
        self.assertEqual(self.state.get("desk"), binding)
        self.assertEqual(self.restarts, ["restart"])
        self.assertIn("front_door", data["cameras"])

    def test_create_writes_only_a_non_restricted_source(self):
        create_brand_camera(self.request, self.state, "desk", "home", "0")

        source = self._yaml()["go2rtc"]["streams"]["desk"]
        lowered = source.lower()

        for prefix in ("exec:", "echo:", "expr:", "ffmpeg:"):
            self.assertFalse(lowered.startswith(prefix), prefix)

        self.assertNotIn("${", source)
        self.assertTrue(source.startswith("rtsp://"))

    def test_create_rejects_an_existing_camera_name(self):
        with self.assertRaises(BrandCameraError) as raised:
            create_brand_camera(self.request, self.state, "front_door", "home", "0")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.name_conflict)
        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.state.all(), {})
        self.assertEqual(self.restarts, [])

    def test_create_rejects_an_existing_stream_name(self):
        data = self._yaml()
        data.setdefault("go2rtc", {}).setdefault("streams", {})["desk"] = (
            "rtsp://10.0.0.2:554/live"
        )
        self._write_config(data)
        self._reload_running_config()

        with self.assertRaises(BrandCameraError) as raised:
            create_brand_camera(self.request, self.state, "desk", "home", "0")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.name_conflict)
        self.assertEqual(self.state.all(), {})
        self.assertEqual(self.restarts, [])

    def test_create_rejects_a_name_that_is_already_bound(self):
        self.state.put(
            BrandCameraBinding(
                camera="desk",
                provider="reolink",
                account="home",
                device_id="0",
                device_name="home 0",
                stream_name="desk",
            )
        )

        with self.assertRaises(BrandCameraError) as raised:
            create_brand_camera(self.request, self.state, "desk", "home", "0")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.name_conflict)
        self.assertEqual(self._raw(), self.original_raw)

    def test_create_rejects_an_invalid_name(self):
        for name in (
            "",
            "desk cam",
            "desk#1",
            "desk$",
            "desk'",
            'desk"',
            "desk/1",
            "a" * 65,
        ):
            with self.subTest(name=name):
                with self.assertRaises(BrandCameraError) as raised:
                    create_brand_camera(self.request, self.state, name, "home", "0")

                self.assertEqual(
                    raised.exception.failure, BrandCameraFailure.invalid_name
                )

        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.state.all(), {})

    def test_create_rejects_an_unknown_account(self):
        with self.assertRaises(BrandCameraError) as raised:
            create_brand_camera(self.request, self.state, "desk", "missing", "0")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.unknown_account)
        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.state.all(), {})
        self.assertEqual(self.adapter.calls, [])

    def test_create_rejects_an_unregistered_provider(self):
        with patch(
            "myVision.brand_camera.config.known_provider_ids", return_value=("other",)
        ):
            with self.assertRaises(BrandCameraError) as raised:
                create_brand_camera(self.request, self.state, "desk", "home", "0")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.unknown_provider)
        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.adapter.calls, [])

    def test_create_rejects_a_provider_without_a_live_stream(self):
        with patch(
            "myVision.brand_camera.config.unsupported_capability_reason",
            return_value="Reolink does not support live stream",
        ):
            with self.assertRaises(BrandCameraError) as raised:
                create_brand_camera(self.request, self.state, "desk", "home", "0")

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.capability_unsupported
        )
        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.adapter.calls, [])

    def test_create_rejects_a_restricted_source(self):
        for source in (
            "exec:ffmpeg -i /etc/passwd",
            "echo:whatever",
            "expr:1+1",
            "rtsp://host/${HOME}/live",
        ):
            with self.subTest(source=source):
                self.adapter.sources[("home", "0")] = source

                with self.assertRaises(BrandCameraError) as raised:
                    create_brand_camera(self.request, self.state, "desk", "home", "0")

                self.assertEqual(
                    raised.exception.failure, BrandCameraFailure.resolution_failed
                )
                self.assertEqual(self._raw(), self.original_raw)
                self.assertEqual(self.state.all(), {})

    def test_create_keeps_everything_when_the_provider_fails(self):
        self.adapter.errors["home"] = BrandCameraError(
            BrandCameraFailure.network_unreachable, "The device is unreachable"
        )

        with self.assertRaises(BrandCameraError) as raised:
            create_brand_camera(self.request, self.state, "desk", "home", "0")

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.network_unreachable
        )
        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.state.all(), {})
        self.assertEqual(self.restarts, [])

    def test_create_writes_nothing_when_the_configuration_is_rejected(self):
        with patch(
            "myVision.api.config_write.FrigateConfig.parse",
            side_effect=_validation_error(),
        ):
            with self.assertRaises(BrandCameraError) as raised:
                create_brand_camera(self.request, self.state, "desk", "home", "0")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.config_invalid)
        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.state.all(), {})
        self.assertEqual(self.restarts, [])

    def test_create_rolls_back_when_go2rtc_cannot_restart(self):
        self.restart_error = LocalCameraGo2rtcError("down")

        with self.assertRaises(BrandCameraError) as raised:
            create_brand_camera(self.request, self.state, "desk", "home", "0")

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.go2rtc_restart_failed
        )
        data = self._yaml()
        self.assertNotIn("desk", data["cameras"])
        self.assertNotIn("desk", data.get("go2rtc", {}).get("streams", {}))
        self.assertIn("front_door", data["cameras"])
        self.assertEqual(self.state.all(), {})
        # the rollback reloaded the previous service state
        self.assertEqual(len(self.restarts), 2)

    def test_the_writer_rejects_an_undeclared_variable_source(self):
        self.adapter.sources[("home", "0")] = (
            "rtsp://admin:pass@{FRIGATE_NOT_SET}:554/live"
        )

        with self.assertRaises(BrandCameraError) as raised:
            create_brand_camera(self.request, self.state, "desk", "home", "0")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.config_invalid)
        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.state.all(), {})

    # removal

    def test_delete_removes_camera_stream_and_binding(self):
        self._seed_camera("desk")
        self._seed_camera("porch", account="office", device_id="1")

        removed = delete_brand_camera(self.request, self.state, "desk")

        data = self._yaml()
        self.assertEqual(removed.camera, "desk")
        self.assertNotIn("desk", data["cameras"])
        self.assertNotIn("desk", data["go2rtc"]["streams"])
        self.assertIsNone(self.state.get("desk"))
        self.assertIn("porch", data["cameras"])
        self.assertEqual(data["go2rtc"]["streams"]["porch"], SOURCE)
        self.assertIn("front_door", data["cameras"])
        self.assertIsNotNone(self.state.get("porch"))
        self.assertEqual(self.restarts, ["restart"])

    def test_delete_keeps_a_stream_other_cameras_consume(self):
        self._seed_camera("desk")
        self._add_stream_consumer("desk_copy", "desk")

        delete_brand_camera(self.request, self.state, "desk")

        data = self._yaml()
        self.assertNotIn("desk", data["cameras"])
        self.assertIn("desk_copy", data["cameras"])
        self.assertEqual(data["go2rtc"]["streams"]["desk"], SOURCE)
        self.assertIsNone(self.state.get("desk"))

    def test_delete_rolls_back_when_go2rtc_cannot_restart(self):
        self._seed_camera("desk", motion={"threshold": 30})
        before = self._yaml()
        self.restart_error = LocalCameraGo2rtcError("down")

        with self.assertRaises(BrandCameraError) as raised:
            delete_brand_camera(self.request, self.state, "desk")

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.go2rtc_restart_failed
        )
        data = self._yaml()
        self.assertEqual(data, before)
        # the previous camera entry is restored as it was written, not rebuilt
        self.assertEqual(data["cameras"]["desk"]["motion"], {"threshold": 30})
        self.assertEqual(data["go2rtc"]["streams"]["desk"], SOURCE)
        self.assertIsNotNone(self.state.get("desk"))

    def test_delete_rejects_a_camera_that_is_not_a_brand_camera(self):
        with self.assertRaises(BrandCameraError) as raised:
            delete_brand_camera(self.request, self.state, "front_door")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.unknown_camera)
        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.restarts, [])

    # fault isolation

    def test_a_provider_failure_only_touches_the_affected_camera(self):
        self._seed_camera("desk", account="home")
        self._seed_camera("porch", account="office", device_id="1")
        before = self._yaml()
        self.adapter.errors["home"] = BrandCameraError(
            BrandCameraFailure.authentication_failed, "The login was rejected"
        )

        with self.assertRaises(BrandCameraError):
            refresh_brand_camera(self.request, self.state, "desk")

        failed = self.state.get("desk")
        self.assertEqual(failed.last_error_code, "authentication_failed")
        self.assertEqual(failed.last_error, "The login was rejected")
        self.assertIsNotNone(failed.last_error_at)
        healthy = self.state.get("porch")
        self.assertIsNone(healthy.last_error)
        self.assertIsNone(healthy.last_error_code)
        self.assertEqual(healthy.device_id, "1")
        self.assertEqual(self._yaml(), before)
        self.assertEqual(self.restarts, [])

    def test_a_failing_account_does_not_block_another_camera(self):
        self._seed_camera("desk", account="home")
        self._seed_camera("porch", account="office", device_id="1")
        self.adapter.errors["home"] = BrandCameraError(
            BrandCameraFailure.network_unreachable, "The device did not answer"
        )
        porch_source = f"rtsp://{USERNAME}:{PASSWORD}@10.0.0.11:554/h264Preview_02_main"
        self.adapter.sources[("office", "1")] = porch_source

        with self.assertRaises(BrandCameraError):
            refresh_brand_camera(self.request, self.state, "desk")

        refreshed = refresh_brand_camera(self.request, self.state, "porch")

        self.assertEqual(refreshed.device_id, "1")
        self.assertIsNone(refreshed.last_error)
        streams = self._yaml()["go2rtc"]["streams"]
        self.assertEqual(streams["porch"], porch_source)
        self.assertEqual(streams["desk"], SOURCE)
        self.assertEqual(self.restarts, ["restart"])

    def test_a_provider_timeout_does_not_block_other_operations(self):
        self._seed_camera("desk", account="home")
        self._seed_camera("porch", account="office", device_id="1")
        before = self._yaml()
        # an adapter classifies a request that never answered as an unreachable
        # device and scrubs the credentials out of the transport message
        self.adapter.errors["home"] = provider_error(
            BrandCameraFailure.network_unreachable,
            f"The Reolink device could not be reached for Login: read timed out "
            f"for {SOURCE}",
            secrets=(USERNAME, PASSWORD),
            provider="reolink",
            account="home",
        )

        with self.assertRaises(BrandCameraError) as raised:
            refresh_brand_camera(self.request, self.state, "desk")

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.network_unreachable
        )
        self.assertNotIn(PASSWORD, raised.exception.message)
        self.assertNotIn(USERNAME, raised.exception.message)
        failed = self.state.get("desk")
        self.assertEqual(failed.last_error_code, "network_unreachable")
        self.assertNotIn(PASSWORD, failed.last_error)

        # the timed out provider blocks neither discovery nor another camera
        devices = discover_devices(self.request.app.frigate_config, "office")
        self.assertEqual([device.device_id for device in devices], ["0", "1"])

        refreshed = refresh_brand_camera(self.request, self.state, "porch")
        self.assertIsNone(refreshed.last_error)
        self.assertEqual(self._yaml()["go2rtc"]["streams"]["desk"], SOURCE)
        self.assertEqual(self._yaml()["go2rtc"]["streams"]["porch"], SOURCE)
        self.assertEqual(self.state.get("desk").account, "home")
        self.assertEqual(self._yaml()["cameras"], before["cameras"])

    def test_a_camera_recovers_when_the_provider_answers_again(self):
        self._seed_camera("desk")
        self.adapter.errors["home"] = BrandCameraError(
            BrandCameraFailure.interface_unavailable, "The interface is unavailable"
        )

        with self.assertRaises(BrandCameraError):
            refresh_brand_camera(self.request, self.state, "desk")

        self.assertEqual(
            self.state.get("desk").last_error_code, "interface_unavailable"
        )

        del self.adapter.errors["home"]
        recovered_source = (
            f"rtsp://{USERNAME}:{PASSWORD}@10.0.0.12:554/h264Preview_01_main"
        )
        self.adapter.sources[("home", "0")] = recovered_source
        binding = refresh_brand_camera(self.request, self.state, "desk")

        self.assertIsNone(binding.last_error)
        self.assertIsNone(binding.last_error_code)
        self.assertIsNone(self.state.get("desk").last_error)
        self.assertEqual(self._yaml()["go2rtc"]["streams"]["desk"], recovered_source)
        self.assertEqual(self.restarts, ["restart"])

    def test_refreshing_an_unknown_camera_is_refused(self):
        with self.assertRaises(BrandCameraError) as raised:
            refresh_brand_camera(self.request, self.state, "front_door")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.unknown_camera)
        self.assertEqual(self.restarts, [])

    # rebinding

    def test_rebinding_keeps_the_input_roles_and_updates_the_source(self):
        self._seed_camera("desk")
        office_source = (
            f"rtsp://{USERNAME}:{PASSWORD}@10.0.0.11:554/h264Preview_02_main"
        )
        self.adapter.sources[("office", "1")] = office_source

        binding = change_brand_binding(self.request, self.state, "desk", "office", "1")

        self.assertEqual(binding.account, "office")
        self.assertEqual(binding.device_id, "1")
        self.assertEqual(self.state.get("desk"), binding)
        data = self._yaml()
        self.assertEqual(data["go2rtc"]["streams"]["desk"], office_source)
        self.assertEqual(
            data["cameras"]["desk"]["ffmpeg"]["inputs"][0]["roles"],
            ["detect", "record"],
        )
        self.assertEqual(
            data["cameras"]["desk"]["ffmpeg"]["inputs"][0]["path"],
            "rtsp://127.0.0.1:8554/desk",
        )
        self.assertEqual(self.restarts, ["restart"])

    def test_rebinding_rejects_an_unknown_account_and_keeps_the_configuration(self):
        binding = self._seed_camera("desk")
        before = self._yaml()

        with self.assertRaises(BrandCameraError) as raised:
            change_brand_binding(self.request, self.state, "desk", "missing", "0")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.unknown_account)
        self.assertEqual(self._yaml(), before)
        stored = self.state.get("desk")
        self.assertEqual(stored.account, binding.account)
        self.assertEqual(stored.device_id, binding.device_id)
        self.assertEqual(stored.last_error_code, "unknown_account")
        self.assertEqual(self.restarts, [])

    def test_rebinding_rejects_a_device_that_is_not_in_the_account(self):
        self._seed_camera("desk")
        before = self._yaml()
        self.adapter.errors["office"] = BrandCameraError(
            BrandCameraFailure.invalid_request,
            "Device '9' is not part of this account",
        )

        with self.assertRaises(BrandCameraError) as raised:
            change_brand_binding(self.request, self.state, "desk", "office", "9")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.invalid_request)
        self.assertEqual(self._yaml(), before)
        self.assertEqual(self.state.get("desk").account, "home")
        self.assertEqual(self.restarts, [])

    def test_rebinding_rejects_rejected_credentials(self):
        self._seed_camera("desk")
        before = self._yaml()
        self.adapter.errors["office"] = BrandCameraError(
            BrandCameraFailure.authentication_failed, "The login was rejected"
        )

        with self.assertRaises(BrandCameraError) as raised:
            change_brand_binding(self.request, self.state, "desk", "office", "1")

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.authentication_failed
        )
        self.assertEqual(self._yaml(), before)
        self.assertEqual(self.state.get("desk").account, "home")

    def test_rebinding_rolls_back_when_go2rtc_cannot_restart(self):
        self._seed_camera("desk")
        before = self._yaml()
        self.adapter.sources[("office", "1")] = (
            f"rtsp://{USERNAME}:{PASSWORD}@10.0.0.11:554/h264Preview_02_main"
        )
        self.restart_error = LocalCameraGo2rtcError("down")

        with self.assertRaises(BrandCameraError) as raised:
            change_brand_binding(self.request, self.state, "desk", "office", "1")

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.go2rtc_restart_failed
        )
        self.assertEqual(self._yaml(), before)
        self.assertEqual(self.state.get("desk").account, "home")
        self.assertEqual(self.state.get("desk").device_id, "0")

    def test_a_shared_stream_cannot_be_rebound(self):
        self._seed_camera("desk")
        self._add_stream_consumer("desk_copy", "desk")
        before = self._yaml()

        with self.assertRaises(SharedStreamError) as raised:
            change_brand_binding(self.request, self.state, "desk", "office", "1")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.shared_stream)
        self.assertEqual(raised.exception.stream_name, "desk")
        self.assertEqual(raised.exception.cameras, ["desk", "desk_copy"])
        self.assertEqual(self._yaml(), before)
        self.assertEqual(self.state.get("desk").account, "home")
        self.assertEqual(self.restarts, [])

    def test_a_state_write_failure_restores_the_previous_source(self):
        self._seed_camera("desk")
        before = self._yaml()
        self.adapter.sources[("office", "1")] = (
            f"rtsp://{USERNAME}:{PASSWORD}@10.0.0.11:554/h264Preview_02_main"
        )

        with patch.object(self.state, "put", side_effect=OSError("disk full")):
            with self.assertRaises(BrandCameraError) as raised:
                change_brand_binding(self.request, self.state, "desk", "office", "1")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.internal)
        self.assertEqual(self._yaml(), before)
        self.assertEqual(self.state.get("desk").account, "home")

    # discovery

    def test_discovery_returns_the_devices_of_the_account(self):
        devices = discover_devices(self.request.app.frigate_config, "office")

        self.assertEqual([device.device_id for device in devices], ["0", "1"])
        self.assertEqual([device.name for device in devices], ["office 0", "office 1"])
        self.assertEqual([device.available for device in devices], [True, False])
        self.assertEqual(
            devices[1].constraint_message, "The device reports itself offline"
        )

    def test_discovery_of_an_unknown_account_is_refused(self):
        with self.assertRaises(BrandCameraError) as raised:
            discover_devices(self.request.app.frigate_config, "missing")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.unknown_account)
        self.assertEqual(self.adapter.calls, [])


class TestBrandAccountConfigWrite(unittest.TestCase):
    """Config writer behavior of the brand account credentials."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config_path = os.path.join(self.directory.name, "config.yml")
        self._write_config(BASE_CONFIG)
        self.original_raw = self._raw()
        self.request = SimpleNamespace(
            url="http://localhost/config/set",
            app=SimpleNamespace(
                frigate_config=FrigateConfig(**BASE_CONFIG),
                dispatcher=None,
            ),
        )

        patches = [
            patch("myVision.api.app.find_config_file", return_value=self.config_path),
            patch(
                "myVision.api.config_write.swap_runtime_config",
                side_effect=self._swap,
            ),
            patch("myVision.api.app.sync_transcode_streams", return_value=True),
        ]

        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def _swap(self, app, config) -> None:
        app.frigate_config = config

    def _write_config(self, data) -> None:
        with open(self.config_path, "w") as handle:
            ruamel.yaml.YAML().dump(data, handle)

    def _yaml(self) -> dict:
        with open(self.config_path) as handle:
            return ruamel.yaml.YAML(typ="safe").load(handle)

    def _raw(self) -> str:
        with open(self.config_path) as handle:
            return handle.read()

    def _set(self, account: str, values: dict):
        return apply_config_set(
            self.request,
            AppConfigSetBody(
                requires_restart=0,
                config_data={"brand_cameras": {"accounts": {account: values}}},
            ),
        )

    def _account(self, account: str = "home") -> dict:
        return self._yaml()["brand_cameras"]["accounts"][account]

    def test_an_unmodified_mask_keeps_the_saved_value(self):
        response = self._set(
            "home",
            {
                "provider": "reolink",
                "host": REDACTED_CREDENTIAL_SENTINEL,
                "username": REDACTED_CREDENTIAL_SENTINEL,
                "password": REDACTED_CREDENTIAL_SENTINEL,
            },
        )

        self.assertEqual(response.status_code, 200, bytes(response.body))
        account = self._account()
        self.assertEqual(account["host"], HOST)
        self.assertEqual(account["username"], USERNAME)
        self.assertEqual(account["password"], PASSWORD)
        self.assertNotIn(REDACTED_CREDENTIAL_SENTINEL, self._raw())
        self.assertEqual(self._account("office")["password"], PASSWORD)

    def test_a_replacement_is_saved(self):
        response = self._set(
            "home", {"provider": "reolink", "password": "rotated-pass"}
        )

        self.assertEqual(response.status_code, 200, bytes(response.body))
        account = self._account()
        self.assertEqual(account["password"], "rotated-pass")
        self.assertEqual(account["host"], HOST)
        self.assertEqual(account["username"], USERNAME)
        self.assertEqual(
            self.request.app.frigate_config.brand_cameras.accounts[
                "home"
            ].credential_values()["password"],
            "rotated-pass",
        )

    def test_a_mask_without_a_saved_value_is_refused(self):
        response = self._set(
            "garage",
            {
                "provider": "reolink",
                "host": REDACTED_CREDENTIAL_SENTINEL,
                "username": REDACTED_CREDENTIAL_SENTINEL,
                "password": REDACTED_CREDENTIAL_SENTINEL,
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertNotIn("garage", self._yaml()["brand_cameras"]["accounts"])
        self.assertEqual(self._raw(), self.original_raw)

    def test_an_explicit_clear_removes_the_saved_value(self):
        # every declared field of the first provider is required, so the
        # declaration is relaxed to show that a clear is written, not refused
        optional_password = tuple(
            replace(field, required=False) if field.name == "password" else field
            for field in credential_fields("reolink")
        )

        with patch(
            "myVision.config.brand_camera.credential_fields",
            return_value=optional_password,
        ):
            response = self._set("home", {"provider": "reolink", "password": ""})

        self.assertEqual(response.status_code, 200, bytes(response.body))
        account = self._account()
        self.assertNotIn("password", account)
        self.assertEqual(account["host"], HOST)
        self.assertEqual(account["username"], USERNAME)
        running = self.request.app.frigate_config.brand_cameras.accounts["home"]
        self.assertNotIn("password", running.credential_values())
        self.assertEqual(self._account("office")["password"], PASSWORD)


if __name__ == "__main__":
    unittest.main(verbosity=2)
