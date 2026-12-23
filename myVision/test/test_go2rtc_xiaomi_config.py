"""Tests for Xiaomi go2rtc configuration handling."""

import unittest

from myVision.api.app import _redact_go2rtc_credentials
from myVision.config.config import RestreamConfig
from myVision.util.config import REDACTED_CREDENTIAL_SENTINEL
from myVision.util.services import is_restricted_go2rtc_source

_XIAOMI_STREAM = (
    "xiaomi://1234567890:cn@192.168.1.13?did=9876543210&model=chuangmi.camera.81ac1"
)


class TestXiaomiGo2rtcConfig(unittest.TestCase):
    def test_restream_config_preserves_xiaomi_account_and_stream(self):
        config = RestreamConfig(
            xiaomi={"1234567890": "V1:secret-token"},
            streams={"xiaomi_c700": _XIAOMI_STREAM},
        )

        dumped = config.model_dump()

        self.assertEqual(dumped["xiaomi"], {"1234567890": "V1:secret-token"})
        self.assertEqual(dumped["streams"], {"xiaomi_c700": _XIAOMI_STREAM})

    def test_xiaomi_source_is_not_restricted(self):
        self.assertFalse(is_restricted_go2rtc_source(_XIAOMI_STREAM))

    def test_redacts_xiaomi_account_tokens(self):
        go2rtc = {"xiaomi": {"1234567890": "V1:secret-token"}}

        _redact_go2rtc_credentials(go2rtc)

        self.assertEqual(go2rtc["xiaomi"]["1234567890"], REDACTED_CREDENTIAL_SENTINEL)


if __name__ == "__main__":
    unittest.main()
