"""Tests for the server side always allow policy of the chat write tools."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from myVision.api import chat as chat_api
from myVision.api.agent_permissions import AlwaysAllowPolicy
from myVision.config.classification import SemanticSearchModelEnum

WRITE_TOOL = "create_export"
READ_TOOL = "search_objects"


def _request(username: str = "alice") -> SimpleNamespace:
    config = SimpleNamespace(
        semantic_search=SimpleNamespace(
            enabled=False,
            model=SemanticSearchModelEnum.jinav2,
        ),
        classification=SimpleNamespace(custom={}),
    )
    return SimpleNamespace(
        app=SimpleNamespace(frigate_config=config),
        headers={"remote-user": username},
    )


def _payload(response) -> dict:
    return json.loads(response.body)


class TestAlwaysAllowEndpoints(unittest.TestCase):
    """The policy lives on the server, so every browser sees the same list."""

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.path = Path(self._tempdir.name) / "chat_always_allow.json"
        patcher = patch.object(
            chat_api,
            "AlwaysAllowPolicy",
            lambda: AlwaysAllowPolicy(path=self.path),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_nothing_is_always_allowed_by_default(self) -> None:
        self.assertEqual(_payload(chat_api.get_always_allow(_request())), {"tools": []})

    def test_a_write_tool_is_always_allowed(self) -> None:
        added = chat_api.add_always_allow(
            _request(), chat_api.AlwaysAllowRequest(tool=WRITE_TOOL)
        )

        self.assertEqual(_payload(added), {"tools": [WRITE_TOOL]})
        self.assertEqual(
            _payload(chat_api.get_always_allow(_request())), {"tools": [WRITE_TOOL]}
        )

    def test_a_read_tool_is_refused(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            chat_api.add_always_allow(
                _request(), chat_api.AlwaysAllowRequest(tool=READ_TOOL)
            )

        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(_payload(chat_api.get_always_allow(_request())), {"tools": []})

    def test_an_unknown_tool_is_refused(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            chat_api.add_always_allow(
                _request(), chat_api.AlwaysAllowRequest(tool="rm_rf")
            )

        self.assertEqual(raised.exception.status_code, 400)

    def test_the_tools_are_kept_per_user(self) -> None:
        chat_api.add_always_allow(
            _request("alice"), chat_api.AlwaysAllowRequest(tool=WRITE_TOOL)
        )

        self.assertEqual(
            _payload(chat_api.get_always_allow(_request("bob"))), {"tools": []}
        )

    def test_clearing_removes_every_tool(self) -> None:
        chat_api.add_always_allow(
            _request(), chat_api.AlwaysAllowRequest(tool=WRITE_TOOL)
        )
        chat_api.add_always_allow(
            _request(), chat_api.AlwaysAllowRequest(tool="set_camera_state")
        )

        cleared = chat_api.clear_always_allow(_request())

        self.assertEqual(_payload(cleared), {"success": True, "tools": []})
        self.assertEqual(_payload(chat_api.get_always_allow(_request())), {"tools": []})

    def test_clearing_without_any_tool_succeeds(self) -> None:
        self.assertEqual(
            _payload(chat_api.clear_always_allow(_request())),
            {"success": True, "tools": []},
        )


class TestAlwaysAllowedTools(unittest.TestCase):
    """Reading the policy never breaks a chat turn."""

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.path = Path(self._tempdir.name) / "chat_always_allow.json"

    def test_the_tools_of_a_user_are_returned(self) -> None:
        AlwaysAllowPolicy(path=self.path).allow("alice", WRITE_TOOL)

        with patch.object(
            chat_api,
            "AlwaysAllowPolicy",
            lambda: AlwaysAllowPolicy(path=self.path),
        ):
            self.assertEqual(chat_api._always_allowed_tools("alice"), {WRITE_TOOL})
            self.assertEqual(chat_api._always_allowed_tools("bob"), set())

    def test_an_unreadable_policy_leaves_no_tool_allowed(self) -> None:
        with patch.object(
            chat_api, "AlwaysAllowPolicy", side_effect=OSError("no such file")
        ):
            self.assertEqual(chat_api._always_allowed_tools("alice"), set())


if __name__ == "__main__":
    unittest.main()
