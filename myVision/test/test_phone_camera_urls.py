"""Tests for phone camera pairing URL resolution."""

import socket
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from myVision.phone_camera.urls import resolve_pairing_url


def _request(
    *,
    headers: dict[str, str] | None = None,
    scheme: str = "http",
    netloc: str = "127.0.0.1:5000",
):
    return SimpleNamespace(
        headers=headers or {},
        url=SimpleNamespace(scheme=scheme, netloc=netloc),
    )


class TestPhoneCameraUrls(unittest.TestCase):
    def test_public_url_is_ready_and_keeps_path_prefix(self):
        resolution = resolve_pairing_url(
            _request(),
            "https://nvr.example.com:8971/myvision/",
            "phone",
            "ABC123",
            interface_port=8971,
        )

        assert resolution.status == "ready"
        assert resolution.pairing_url == (
            "https://nvr.example.com:8971/myvision/phone-camera.html"
            "?camera=phone&code=ABC123"
        )
        assert resolution.options[0].source == "public_url"
        assert resolution.options[0].usable is True

    def test_loopback_public_url_is_not_usable(self):
        resolution = resolve_pairing_url(
            _request(),
            "https://127.0.0.1:8971/",
            "phone",
            "ABC123",
            interface_port=8971,
        )

        assert resolution.status == "insecure"
        assert resolution.pairing_url is None
        assert resolution.options[0].source == "public_url"
        assert resolution.options[0].usable is False

    def test_forwarded_external_address_becomes_the_pairing_url(self):
        resolution = resolve_pairing_url(
            _request(
                headers={
                    "x-forwarded-host": "192.168.1.20:8971",
                    "x-forwarded-proto": "https",
                }
            ),
            None,
            "phone",
            "ABC123",
            interface_port=8971,
        )

        assert resolution.status == "ready"
        assert resolution.pairing_url == (
            "https://192.168.1.20:8971/phone-camera.html"
            "?camera=phone&code=ABC123"
        )
        assert resolution.options[0].source == "request"

    def test_loopback_request_falls_back_to_lan_interface(self):
        lan = SimpleNamespace(family=socket.AF_INET, address="192.168.1.50")
        with (
            patch(
                "myVision.phone_camera.urls.psutil.net_if_addrs",
                return_value={"wlan0": [lan]},
            ),
            patch(
                "myVision.phone_camera.urls.psutil.net_if_stats",
                return_value={"wlan0": SimpleNamespace(isup=True)},
            ),
            patch(
                "myVision.phone_camera.urls._default_route_interfaces",
                return_value={"wlan0"},
            ),
        ):
            resolution = resolve_pairing_url(
                _request(headers={"host": "127.0.0.1:5173"}),
                None,
                "phone",
                "ABC123",
                interface_port=5173,
            )

        assert resolution.status == "insecure"
        assert resolution.pairing_url is None
        option = resolution.options[0]
        assert option.source == "interface"
        assert option.interface == "wlan0"
        assert option.url == (
            "http://192.168.1.50:5173/phone-camera.html"
            "?camera=phone&code=ABC123"
        )

    def test_ingress_path_is_included_in_request_url(self):
        resolution = resolve_pairing_url(
            _request(
                headers={
                    "host": "192.168.1.20:8971",
                    "x-forwarded-proto": "https",
                    "x-ingress-path": "/myvision/",
                }
            ),
            None,
            "phone",
            "ABC123",
            interface_port=8971,
        )

        assert resolution.pairing_url == (
            "https://192.168.1.20:8971/myvision/phone-camera.html"
            "?camera=phone&code=ABC123"
        )

    def test_unavailable_when_no_address_is_reachable(self):
        with (
            patch(
                "myVision.phone_camera.urls.psutil.net_if_addrs",
                return_value={},
            ),
            patch(
                "myVision.phone_camera.urls.psutil.net_if_stats",
                return_value={},
            ),
        ):
            resolution = resolve_pairing_url(
                _request(headers={"host": "localhost:5000"}),
                None,
                "phone",
                "ABC123",
                interface_port=8971,
            )

        assert resolution.status == "unavailable"
        assert resolution.pairing_url is None
        assert resolution.options == ()


if __name__ == "__main__":
    unittest.main()
