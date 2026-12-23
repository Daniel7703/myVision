"""Boundary and compatibility checks for the refactored chat modules."""

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace

import myVision.api.chat as chat_api
from myVision.chat import attachments, persistence, schemas, streaming, tooling

ROOT = Path(__file__).resolve().parents[2]


def _direct_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module)
    return imports


class TestChatModuleBoundaries(unittest.TestCase):
    def test_domain_modules_do_not_import_route_module(self):
        for module in (attachments, persistence, schemas, streaming, tooling):
            source = Path(module.__file__)
            imports = _direct_imports(source)
            self.assertNotIn("myVision.api.chat", imports, module.__name__)

    def test_persistence_has_no_transport_layer_dependency(self):
        imports = _direct_imports(Path(persistence.__file__))
        self.assertFalse(
            any(name == "fastapi" or name.startswith("fastapi.") for name in imports)
        )

    def test_route_module_reexports_compatibility_symbols(self):
        for name in (
            "TOOL_REJECTED_RESULT",
            "_append_messages",
            "_pending_tool_calls_from_tail",
            "_with_server_ids",
            "_tool_calls_awaiting_approval",
            "_execute_pending_tools",
            "_execute_tool_internal",
            "chat_completion",
            "get_tools",
        ):
            self.assertTrue(hasattr(chat_api, name), name)

        self.assertEqual(
            chat_api.TOOL_REJECTED_RESULT,
            {"error": "user_rejected"},
        )

    def test_chat_routes_remain_registered(self):
        paths = {route.path for route in chat_api.router.routes}

        expected = {
            "/chat/conversations",
            "/chat/conversations/{conversation_id}",
            "/chat/attachments",
            "/chat/attachments/{attachment_id}/content",
            "/chat/tools",
            "/chat/always-allow",
            "/chat/execute",
            "/chat/completion",
            "/vlm/monitor",
        }
        self.assertTrue(expected.issubset(paths), expected - paths)

    def test_conversation_serialization_contract(self):
        conversation = SimpleNamespace(
            id="conv-1",
            title="Test",
            frozen_at=None,
            created_at=None,
            updated_at=None,
        )

        self.assertEqual(
            set(persistence.serialize_conversation(conversation)),
            {"id", "title", "frozen_at", "created_at", "updated_at"},
        )


if __name__ == "__main__":
    unittest.main()
