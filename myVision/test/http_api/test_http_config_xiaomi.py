"""Tests for Xiaomi credential redaction in the config API."""

from myVision.models import Event, Recordings, ReviewSegment
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from myVision.util.config import REDACTED_CREDENTIAL_SENTINEL

_XIAOMI_STREAM = (
    "xiaomi://1234567890:cn@192.168.1.13?did=9876543210&model=chuangmi.camera.81ac1"
)


class TestXiaomiConfigRedaction(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.minimal_config["models"] = [
            {"devices": ["cpu"], "labelmap_path": "labelmap.txt"}
        ]
        self.minimal_config["go2rtc"] = {
            "xiaomi": {"1234567890": "V1:secret-token"},
            "streams": {"xiaomi_c700": _XIAOMI_STREAM},
        }

    def test_config_redacts_xiaomi_token(self):
        client = AuthTestClient(self.create_app())

        response = client.get("/config")
        if response.status_code == 404:
            response = client.get("/api/config")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("V1:secret-token", response.text)
        self.assertEqual(
            response.json()["go2rtc"]["xiaomi"]["1234567890"],
            REDACTED_CREDENTIAL_SENTINEL,
        )
