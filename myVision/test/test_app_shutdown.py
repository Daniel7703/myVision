"""Tests for the application shutdown path."""

import unittest
from unittest.mock import MagicMock, patch

from myVision.app import UVICORN_GRACEFUL_SHUTDOWN_SECONDS, FrigateApp


class TestUvicornShutdown(unittest.TestCase):
    def test_graceful_shutdown_timeout_is_bounded(self) -> None:
        """A live stream must not block shutdown forever."""
        app = MagicMock()

        with (
            patch("myVision.app.set_file_limit"),
            patch("myVision.app.cleanup_replay_cameras"),
            patch("myVision.app.reap_stale_exports"),
            patch("myVision.app.create_fastapi_app"),
            patch("myVision.app.uvicorn") as uvicorn,
        ):
            FrigateApp.start(app)

        uvicorn.run.assert_called_once()
        timeout = uvicorn.run.call_args.kwargs["timeout_graceful_shutdown"]
        self.assertEqual(timeout, UVICORN_GRACEFUL_SHUTDOWN_SECONDS)
        self.assertGreater(timeout, 0)
