"""Tests for fetching extra user messages after Frigate tool calls."""

import unittest

from chat_harness import agents
from openjiuwen.core.foundation.llm.schema.message import UserMessage


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self.payload = payload

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class FakeClient:
    def __init__(self, response):
        self.response = response
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class FakeContext:
    def __init__(self):
        self.messages = []

    async def add_messages(self, message):
        self.messages.append(message)


def frame_payload():
    return {
        "jsonrpc": "2.0",
        "id": "extra-user-messages",
        "result": {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Video frame 1/2 at 0.50s"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64,AAA"},
                        },
                        {"type": "text", "text": "Video frame 2/2 at 1.50s"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64,BBB"},
                        },
                    ],
                }
            ]
        },
    }


class TestExtraUserMessageRail(unittest.IsolatedAsyncioTestCase):
    async def test_after_tool_call_injects_multi_image_message(self):
        client = FakeClient(FakeResponse(200, frame_payload()))
        rail = agents.ExtraUserMessageRail(client_factory=lambda: client)
        rail.configure("http://127.0.0.1:5003/mcp", "run-token")
        context = FakeContext()

        await rail.after_tool_call(type("Ctx", (), {"context": context})())

        self.assertEqual(len(context.messages), 1)
        message = context.messages[0]
        self.assertIsInstance(message, UserMessage)
        self.assertEqual(
            message.content, frame_payload()["result"]["messages"][0]["content"]
        )
        self.assertEqual(len(client.calls), 1)
        url, kwargs = client.calls[0]
        self.assertEqual(url, "http://127.0.0.1:5003/mcp")
        self.assertEqual(
            kwargs["headers"],
            {
                "Authorization": "Bearer run-token",
                "Accept": "application/json",
            },
        )
        self.assertEqual(
            kwargs["json"],
            {
                "jsonrpc": "2.0",
                "id": "extra-user-messages",
                "method": "frigate/take_extra_user_messages",
                "params": {},
            },
        )

    async def test_rails_are_isolated_and_cleared(self):
        client1 = FakeClient(FakeResponse(200, frame_payload()))
        client2 = FakeClient(
            FakeResponse(
                200,
                {
                    "result": {
                        "messages": [
                            {"role": "user", "content": "different run"},
                        ]
                    }
                },
            )
        )
        rail1 = agents.ExtraUserMessageRail(client_factory=lambda: client1)
        rail2 = agents.ExtraUserMessageRail(client_factory=lambda: client2)
        rail1.configure("http://mcp-1/mcp", "token-1")
        rail2.configure("http://mcp-2/mcp", "token-2")
        context1 = FakeContext()
        context2 = FakeContext()

        await rail1.after_tool_call(type("Ctx", (), {"context": context1})())
        await rail2.after_tool_call(type("Ctx", (), {"context": context2})())

        self.assertEqual(
            client1.calls[0][1]["headers"]["Authorization"], "Bearer token-1"
        )
        self.assertEqual(
            client2.calls[0][1]["headers"]["Authorization"], "Bearer token-2"
        )
        self.assertEqual(context1.messages[0].content[0]["type"], "text")
        self.assertEqual(context2.messages[0].content, "different run")

        rail1.clear()
        await rail1.after_tool_call(type("Ctx", (), {"context": context1})())
        self.assertEqual(len(client1.calls), 1)

    async def test_errors_and_unconfigured_rails_are_safe(self):
        unconfigured = agents.ExtraUserMessageRail(
            client_factory=lambda: self.fail("should not be called")
        )
        context = FakeContext()
        await unconfigured.after_tool_call(type("Ctx", (), {"context": context})())
        self.assertEqual(context.messages, [])

        for response in (
            FakeResponse(503, None),
            FakeResponse(200, {"result": {}}),
            RuntimeError("network down"),
        ):
            client = FakeClient(response)
            rail = agents.ExtraUserMessageRail(
                client_factory=lambda client=client: client
            )
            rail.configure("http://mcp/mcp", "token")
            await rail.after_tool_call(type("Ctx", (), {"context": context})())
        self.assertEqual(context.messages, [])

        no_context = agents.ExtraUserMessageRail(
            client_factory=lambda: self.fail("should not be called")
        )
        no_context.configure("http://mcp/mcp", "token")
        await no_context.after_tool_call(type("Ctx", (), {"context": None})())

    async def test_empty_messages_do_not_inject(self):
        client = FakeClient(FakeResponse(200, {"result": {"messages": []}}))
        rail = agents.ExtraUserMessageRail(client_factory=lambda: client)
        rail.configure("http://mcp/mcp", "token")
        context = FakeContext()

        await rail.after_tool_call(type("Ctx", (), {"context": context})())

        self.assertEqual(context.messages, [])

    async def test_agent_instance_detach_clears_rail(self):
        instance = agents.AgentInstance(
            key="test", agent=object(), approval=agents.ApprovalRail()
        )
        instance.configure_extra_messages("http://mcp/mcp", "token")
        self.assertEqual(instance.extra_messages._mcp_url, "http://mcp/mcp")

        await instance.detach_mcp()

        self.assertIsNone(instance.extra_messages._mcp_url)
        self.assertIsNone(instance.extra_messages._run_token)


if __name__ == "__main__":
    unittest.main()
