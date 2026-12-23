#!/usr/bin/env python3
"""Drive a real sidecar against the real Frigate MCP endpoint.

This smoke run starts the Frigate MCP endpoint in this process, starts the
sidecar as a child process with a real model, and then follows runs over the
contract: one read-only run, one read-only run that is cancelled, one full
permission run that pauses on a write tool and is resumed, and one full
permission run that pauses on a write tool and is cancelled instead.

Usage:
    .venv/bin/python docker/chat-agent/smoke/smoke_approval.py \
        --record /tmp/opencode/approval-record.json

The sidecar interpreter and the model credentials come from the environment
(`HARNESS_PYTHON`, `DEEPSEEK_API_KEY`) or from the matching options.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

HARNESS_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import uvicorn  # noqa: E402
from joserfc.jwk import OctKey  # noqa: E402

from myVision.api.agent_permissions import AlwaysAllowPolicy  # noqa: E402
from myVision.api.agent_tokens import (  # noqa: E402
    FULL_MODE,
    READONLY_MODE,
    create_run_token,
)
from myVision.api.mcp_server import MCP_PATH, create_mcp_app  # noqa: E402
from myVision.config.classification import SemanticSearchModelEnum  # noqa: E402

WRITE_TOOLS = {
    "set_camera_state",
    "start_camera_watch",
    "stop_camera_watch",
    "create_export",
}

CAMERAS = ("front", "back")

SYSTEM_PROMPT = (
    "You are the Frigate assistant. Use the tools that are available to you "
    "to answer the user, then answer in one or two sentences."
)

READ_PROMPT = (
    "Call the get_live_context tool for the camera named front, then tell me "
    "in one sentence what it returned."
)

WRITE_PROMPT = (
    "Turn detection off for the camera named front. You must call the "
    "set_camera_state tool with camera='front', feature='detect' and "
    "value='OFF'. Do not ask for confirmation, call the tool and then say "
    "what you did."
)

TERMINAL_STATUSES = {"completed", "cancelled", "failed"}


def free_port() -> int:
    """Return a port nothing is listening on."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def request_json(
    url: str,
    body: Any = None,
    *,
    method: str | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 60.0,
) -> tuple[int, Any]:
    """Send one JSON request and return the status with the parsed body."""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url,
        data=data,
        method=method or ("POST" if data is not None else "GET"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            **(headers or {}),
        },
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode()
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as err:
        raw = err.read().decode()
        try:
            return err.code, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return err.code, {"raw": raw}


def read_events(
    base_url: str, run_id: str, *, after: int = 0, timeout: float = 240.0
) -> list[dict[str, Any]]:
    """Read the events of a run after a sequence number until it goes quiet."""
    url = f"{base_url}/v1/runs/{run_id}/events?after={after}"
    request = urllib.request.Request(url, headers={"Accept": "application/x-ndjson"})
    events: list[dict[str, Any]] = []

    with urllib.request.urlopen(request, timeout=timeout) as response:
        for raw in response:
            line = raw.decode("utf-8").strip()
            if line:
                events.append(json.loads(line))

    return events


def bare_tool_name(name: str) -> str:
    """Return a tool name without the prefix the harness shows the model."""
    return name.split("mcp_frigate_", 1)[-1]


def block_tree(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fold the block events of a run into the blocks they describe."""
    blocks: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    for event in events:
        kind = event.get("type")
        block_id = event.get("block_id")

        if kind == "block.start" and block_id:
            blocks[block_id] = {
                "id": block_id,
                "kind": event.get("kind"),
                "title": event.get("title"),
                "parent_id": event.get("parent_id"),
                "status": "running",
                "text": "",
            }
            order.append(block_id)
        elif kind == "block.delta" and block_id in blocks:
            blocks[block_id]["text"] += event.get("delta") or ""
        elif kind == "block.end" and block_id in blocks:
            blocks[block_id]["status"] = event.get("status")

    return [blocks[block_id] for block_id in order]


def render_blocks(blocks: list[dict[str, Any]]) -> list[str]:
    """Return the block tree as indented lines."""
    depth: dict[str, int] = {}
    lines: list[str] = []

    for block in blocks:
        parent = block.get("parent_id")
        level = depth.get(parent, -1) + 1 if parent else 0
        depth[block["id"]] = level
        title = block.get("title") or ""
        text = (block.get("text") or "").replace("\n", " ").strip()
        if len(text) > 60:
            text = f"{text[:57]}..."
        lines.append(
            f"{'  ' * level}- {block['kind']} [{block['status']}] {title} {text}".rstrip()
        )

    return lines


def check(record: dict[str, Any], name: str, ok: bool, detail: str = "") -> None:
    """Record one assertion of the smoke run."""
    record["checks"].append({"name": name, "ok": bool(ok), "detail": detail})


class FrigateMcpEndpoint:
    """The real Frigate MCP endpoint, served next to this script.

    The chat tools themselves are replaced with a recorder, so a run can be
    observed without a Frigate installation. Everything else is the shipped
    endpoint: run tokens, the permission gate, the approval gate and the
    camera scope check.
    """

    def __init__(self, workdir: Path) -> None:
        self._secret = OctKey.import_key(b"a" * 64)
        self._policy = AlwaysAllowPolicy(workdir / "chat_always_allow.json")
        self._active: set[str] = set()
        self._approved: dict[str, set[str]] = {}
        self.executed: list[dict[str, Any]] = []

        app = create_mcp_app(
            SimpleNamespace(frigate_config=self._config()),
            self._secret,
            is_run_active=lambda run_id: run_id in self._active,
            always_allow=self._policy,
            is_tool_approved=lambda run_id, name: (
                name in self._approved.get(run_id, set())
            ),
        )

        self._patcher = patch(
            "myVision.api.mcp_server._execute_tool_internal", new=self._execute
        )
        self._patcher.start()

        self._port = free_port()
        self._server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=self._port, log_level="warning")
        )
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()

        deadline = time.monotonic() + 60
        while not self._server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("The MCP endpoint did not start")
            time.sleep(0.1)

        self.url = f"http://127.0.0.1:{self._port}{MCP_PATH}"

    @staticmethod
    def _config() -> SimpleNamespace:
        return SimpleNamespace(
            semantic_search=SimpleNamespace(
                enabled=False, model=SemanticSearchModelEnum.jinav2
            ),
            classification=SimpleNamespace(custom={}),
            networking=SimpleNamespace(listen=SimpleNamespace(internal_port=5000)),
        )

    async def _execute(
        self, name: str, arguments: dict[str, Any], request: Any, cameras: list[str]
    ) -> dict[str, Any]:
        """Stand in for a chat tool and record that the endpoint ran it."""
        self.executed.append(
            {"name": name, "arguments": arguments, "cameras": list(cameras)}
        )
        return {"ok": True, "tool": name, "camera": arguments.get("camera")}

    def token(self, run_id: str, conversation_id: str, mode: str) -> str:
        """Return a run token for one run."""
        return create_run_token(
            self._secret,
            run_id=run_id,
            user="alice",
            role="admin",
            cameras=CAMERAS,
            mode=READONLY_MODE if mode == "readonly" else FULL_MODE,
            conversation_id=conversation_id,
        )

    def begin(self, run_id: str) -> None:
        """Mark a run as active, as the harness registry does."""
        self._active.add(run_id)

    def end(self, run_id: str) -> None:
        """Mark a run as finished, as the harness registry does."""
        self._active.discard(run_id)

    def approve(self, run_id: str, tool: str) -> None:
        """Record that the operator approved a tool in this run."""
        self._approved.setdefault(run_id, set()).add(bare_tool_name(tool))

    def rpc(
        self, method: str, params: dict[str, Any], token: str | None
    ) -> tuple[int, Any]:
        """Send one JSON-RPC request to the endpoint."""
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return request_json(
            self.url,
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            headers=headers,
        )

    def list_tools(self, token: str) -> list[dict[str, Any]]:
        """Return the tool definitions this run token can see."""
        _, payload = self.rpc("tools/list", {}, token)
        return list(payload.get("result", {}).get("tools", []))

    def call_tool(
        self, token: str | None, name: str, arguments: dict[str, Any]
    ) -> tuple[int, Any]:
        """Call a tool directly, bypassing the harness."""
        return self.rpc("tools/call", {"name": name, "arguments": arguments}, token)

    def close(self) -> None:
        """Stop the endpoint and undo the tool recorder."""
        self._server.should_exit = True
        self._thread.join(timeout=15)
        self._patcher.stop()


def spawn_gateway(
    workdir: Path, *, python: str, base_url: str, api_key: str, model: str
) -> tuple[subprocess.Popen[bytes], str, Path]:
    """Start the sidecar and return it with its base URL and log file."""
    port = free_port()
    checkpoints = workdir / "checkpoints"
    skills = workdir / "skills"
    checkpoints.mkdir()
    skills.mkdir()

    env = dict(os.environ)
    env.update(
        {
            "PYTHONPATH": str(HARNESS_ROOT),
            "FRIGATE_HARNESS_HOST": "127.0.0.1",
            "FRIGATE_HARNESS_PORT": str(port),
            "FRIGATE_HARNESS_CHECKPOINT_DIR": str(checkpoints),
            "FRIGATE_HARNESS_SKILLS_DIRS": str(skills),
            "FRIGATE_HARNESS_MODEL_BASE_URL": base_url,
            "FRIGATE_HARNESS_MODEL_API_KEY": api_key,
            "FRIGATE_HARNESS_MODEL_NAME": model,
        }
    )

    log_path = workdir / "gateway.log"
    log = log_path.open("wb")
    process = subprocess.Popen(
        [python, "-m", "chat_harness.main"],
        cwd=str(HARNESS_ROOT),
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )

    return process, f"http://127.0.0.1:{port}", log_path


def wait_until_ready(base_url: str, timeout: float = 240.0) -> dict[str, Any]:
    """Wait for the sidecar to report that it is ready."""
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}

    while time.monotonic() < deadline:
        try:
            _, payload = request_json(f"{base_url}/healthz", timeout=10)
            last = payload
            if payload.get("status") == "ready":
                return payload
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        time.sleep(1.0)

    raise RuntimeError(f"The sidecar did not become ready: {last}")


def drive_run(
    base_url: str,
    mcp: FrigateMcpEndpoint,
    *,
    run_id: str,
    conversation_id: str,
    mode: str,
    agent: str,
    prompt: str,
    on_pause: str | None = None,
    cancel_after_start: bool = False,
    timeout: float = 240.0,
) -> dict[str, Any]:
    """Create one run, follow its events and return what the contract carried."""
    mcp.begin(run_id)
    token = mcp.token(run_id, conversation_id, mode)
    exposed = mcp.list_tools(token)
    executed_before = len(mcp.executed)

    body = {
        "run_id": run_id,
        "conversation_id": conversation_id,
        "agent": agent,
        "mode": mode,
        "mcp_url": mcp.url,
        "run_token": token,
        "system_prompt": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": prompt}],
        "auto_approve": [],
    }
    create_status, created = request_json(f"{base_url}/v1/runs", body)

    run: dict[str, Any] = {
        "run_id": run_id,
        "conversation_id": conversation_id,
        "agent": agent,
        "mode": mode,
        "prompt": prompt,
        "create_status": create_status,
        "create_body": created,
        "exposed_tools": [
            {
                "name": tool.get("name"),
                "read_only": (tool.get("annotations") or {}).get("readOnlyHint"),
            }
            for tool in exposed
        ],
        "pauses": [],
        "checks": [],
    }

    if create_status != 201:
        mcp.end(run_id)
        check(run, "the run was created", False, f"status {create_status}")
        return run

    cancel_status = None
    if cancel_after_start:
        cancel_status, _ = request_json(
            f"{base_url}/v1/runs/{run_id}/cancel", body={}, timeout=30
        )
        run["cancel_status"] = cancel_status

    events: list[dict[str, Any]] = []
    after = 0
    terminal: dict[str, Any] | None = None

    while terminal is None:
        batch = read_events(base_url, run_id, after=after, timeout=timeout)
        if batch:
            events.extend(batch)
            after = events[-1]["seq"]

        terminal = next(
            (event for event in events if event.get("type") == "run.terminal"), None
        )
        if terminal is not None:
            break

        approvals = [
            event for event in batch if event.get("type") == "approval_required"
        ]
        if not approvals:
            _, summary = request_json(f"{base_url}/v1/runs/{run_id}")
            if summary.get("status") in TERMINAL_STATUSES:
                break
            raise RuntimeError(
                f"{run_id} went quiet without a pause or a terminal event: {summary}"
            )

        _, summary = request_json(f"{base_url}/v1/runs/{run_id}")
        pause: dict[str, Any] = {
            "pending": summary.get("pending", []),
            "events": approvals,
            "summary_status": summary.get("status"),
            "executed_before": mcp.executed[executed_before:],
        }

        if on_pause == "approve":
            decisions = []
            for item in summary.get("pending", []):
                mcp.approve(run_id, item["tool"])
                decisions.append({"call_id": item["call_id"], "decision": "approve"})
            pause["decisions"] = decisions
            pause["resume_status"], pause["resume_body"] = request_json(
                f"{base_url}/v1/runs/{run_id}/resume", {"decisions": decisions}
            )
        elif on_pause == "cancel":
            pause["cancel_status"], pause["cancel_body"] = request_json(
                f"{base_url}/v1/runs/{run_id}/cancel", body={}, timeout=30
            )
        else:
            raise RuntimeError(f"{run_id} paused and nothing was told to do")

        run["pauses"].append(pause)

    mcp.end(run_id)
    _, final_summary = request_json(f"{base_url}/v1/runs/{run_id}")

    run["events"] = events
    run["blocks"] = block_tree(events)
    run["terminal"] = terminal
    run["summary"] = final_summary
    run["content"] = "".join(
        event.get("delta") or ""
        for event in events
        if event.get("type") == "content.delta"
    )
    run["mcp_executed"] = mcp.executed[executed_before:]
    run["token"] = token

    seqs = [event.get("seq") for event in events]
    check(
        run,
        "event sequence numbers are unique and increasing",
        len(set(seqs)) == len(seqs) and seqs == sorted(seqs),
        f"{len(seqs)} events",
    )

    return run


def check_common(run: dict[str, Any]) -> None:
    """Assert what every run of this smoke must show."""
    terminal = run.get("terminal") or {}
    check(
        run,
        "the run reached a terminal event",
        bool(terminal),
        json.dumps(terminal),
    )
    check(
        run,
        "the run started with the requested mode",
        any(
            event.get("type") == "run.started" and event.get("mode") == run["mode"]
            for event in run.get("events", [])
        ),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--harness-python",
        default=os.environ.get("HARNESS_PYTHON", "/tmp/opencode/ojw/bin/python"),
        help="Interpreter that has openjiuwen installed",
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get(
            "FRIGATE_HARNESS_MODEL_BASE_URL", "https://api.deepseek.com"
        ),
    )
    parser.add_argument("--model", default="deepseek-chat")
    parser.add_argument("--api-key", default=os.environ.get("DEEPSEEK_API_KEY", ""))
    parser.add_argument("--timeout", type=float, default=240.0)
    parser.add_argument("--record", default="")
    args = parser.parse_args()

    if not args.api_key:
        print("A model API key is required (--api-key or DEEPSEEK_API_KEY)")
        return 2

    record: dict[str, Any] = {"runs": [], "checks": []}

    with tempfile.TemporaryDirectory(prefix="harness-live-") as tmp:
        workdir = Path(tmp)
        mcp = FrigateMcpEndpoint(workdir)
        process, base_url, log_path = spawn_gateway(
            workdir,
            python=args.harness_python,
            base_url=args.base_url,
            api_key=args.api_key,
            model=args.model,
        )

        try:
            health = wait_until_ready(base_url)
            record["health"] = health
            print(f"sidecar ready: {json.dumps(health)}")

            # A request without a run token must be refused.
            status, payload = mcp.call_tool(
                None, "get_live_context", {"camera": "front"}
            )
            check(
                record,
                "a request without a run token is refused",
                status == 401,
                f"status {status} {json.dumps(payload)}",
            )

            readonly = drive_run(
                base_url,
                mcp,
                run_id="run-readonly",
                conversation_id="conv-readonly",
                mode="readonly",
                agent="react",
                prompt=READ_PROMPT,
                timeout=args.timeout,
            )
            record["runs"].append(readonly)

            readonly_cancel = drive_run(
                base_url,
                mcp,
                run_id="run-readonly-cancel",
                conversation_id="conv-readonly-cancel",
                mode="readonly",
                agent="react",
                prompt=READ_PROMPT,
                cancel_after_start=True,
                timeout=args.timeout,
            )
            record["runs"].append(readonly_cancel)

            full = drive_run(
                base_url,
                mcp,
                run_id="run-full",
                conversation_id="conv-full",
                mode="full",
                agent="react",
                prompt=WRITE_PROMPT,
                on_pause="approve",
                timeout=args.timeout,
            )
            record["runs"].append(full)

            full_cancel = drive_run(
                base_url,
                mcp,
                run_id="run-full-cancel",
                conversation_id="conv-full-cancel",
                mode="full",
                agent="react",
                prompt=WRITE_PROMPT,
                on_pause="cancel",
                timeout=args.timeout,
            )
            record["runs"].append(full_cancel)

            # A cancelled run refuses a resume.
            status, payload = request_json(
                f"{base_url}/v1/runs/run-full-cancel/resume",
                {"decisions": [{"call_id": "call-1", "decision": "approve"}]},
            )
            check(
                record,
                "a cancelled run refuses a resume",
                status == 409,
                f"status {status} {json.dumps(payload)}",
            )
        finally:
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
            mcp.close()

            if log_path.exists():
                record["gateway_log_tail"] = log_path.read_text(
                    errors="replace"
                ).splitlines()[-40:]

    _check_runs(record, readonly, readonly_cancel, full, full_cancel)

    if args.record:
        Path(args.record).write_text(json.dumps(record, indent=2, default=str))
        print(f"record written to {args.record}")

    _print_report(record)

    failed = [item for item in _all_checks(record) if not item["ok"]]
    print(
        f"\n{len(_all_checks(record)) - len(failed)} checks passed, {len(failed)} failed"
    )
    for item in failed:
        print(f"  FAILED {item['name']}: {item['detail']}")

    return 1 if failed else 0


def _all_checks(record: dict[str, Any]) -> list[dict[str, Any]]:
    checks = list(record["checks"])
    for run in record["runs"]:
        checks.extend(run["checks"])
    return checks


def _check_runs(
    record: dict[str, Any],
    readonly: dict[str, Any],
    readonly_cancel: dict[str, Any],
    full: dict[str, Any],
    full_cancel: dict[str, Any],
) -> None:
    """Assert what the four runs of this smoke must show."""
    for run in (readonly, readonly_cancel, full, full_cancel):
        check_common(run)

    exposed = {tool["name"] for tool in readonly.get("exposed_tools", [])}
    check(
        readonly,
        "a read-only run does not see the write tools",
        not (exposed & WRITE_TOOLS),
        f"exposed: {sorted(exposed)}",
    )
    check(
        readonly,
        "a read-only run finishes without an approval pause",
        (readonly.get("terminal") or {}).get("status") == "completed"
        and not readonly["pauses"],
        json.dumps(readonly.get("terminal")),
    )
    check(
        readonly,
        "a read-only run answers with text",
        bool(readonly.get("content", "").strip()),
        readonly.get("content", "")[:120],
    )
    check(
        readonly,
        "a read-only run only ran read tools",
        all(call["name"] not in WRITE_TOOLS for call in readonly["mcp_executed"]),
        json.dumps(readonly["mcp_executed"]),
    )
    check(
        readonly,
        "a read-only run produced thinking blocks",
        bool(readonly.get("blocks")),
        f"{len(readonly.get('blocks', []))} blocks",
    )

    check(
        readonly_cancel,
        "a cancelled read-only run ends as cancelled",
        (readonly_cancel.get("terminal") or {}).get("status") == "cancelled",
        json.dumps(readonly_cancel.get("terminal")),
    )
    check(
        readonly_cancel,
        "a cancelled run reports why it stopped",
        bool((readonly_cancel.get("summary") or {}).get("reason")),
        json.dumps(readonly_cancel.get("summary")),
    )

    full_exposed = {tool["name"] for tool in full.get("exposed_tools", [])}
    check(
        full,
        "a full permission run sees the write tools",
        WRITE_TOOLS <= full_exposed,
        f"exposed: {sorted(full_exposed)}",
    )

    if full["pauses"]:
        pause = full["pauses"][0]
        pending_tools = {bare_tool_name(item["tool"]) for item in pause["pending"]}
        check(
            full,
            "the full run paused on a write tool",
            bool(pending_tools & WRITE_TOOLS)
            and pause["summary_status"] == "awaiting_approval",
            json.dumps(pause["pending"]),
        )
        check(
            full,
            "the approval shows the arguments of the call",
            all(item["arguments"] for item in pause["pending"]),
            json.dumps(pause["pending"]),
        )
        check(
            full,
            "nothing ran before the approval",
            all(call["name"] not in WRITE_TOOLS for call in pause["executed_before"]),
            json.dumps(pause["executed_before"]),
        )
        check(
            full,
            "the resume was accepted",
            pause.get("resume_status") == 202,
            f"status {pause.get('resume_status')} {json.dumps(pause.get('resume_body'))}",
        )
    else:
        check(full, "the full run paused on a write tool", False, "no pause")

    check(
        full,
        "the full run ended as completed",
        (full.get("terminal") or {}).get("status") == "completed",
        json.dumps(full.get("terminal")),
    )
    check(
        full,
        "the approved write tool ran through the MCP endpoint",
        any(call["name"] in WRITE_TOOLS for call in full["mcp_executed"]),
        json.dumps(full["mcp_executed"]),
    )
    check(
        full,
        "the full run answers with text",
        bool(full.get("content", "").strip()),
        full.get("content", "")[:120],
    )

    if full_cancel["pauses"]:
        pause = full_cancel["pauses"][0]
        check(
            full_cancel,
            "the cancelled full run paused before running the write tool",
            pause["summary_status"] == "awaiting_approval"
            and all(
                call["name"] not in WRITE_TOOLS for call in pause["executed_before"]
            ),
            json.dumps(pause["pending"]),
        )
        check(
            full_cancel,
            "the cancel was accepted",
            pause.get("cancel_status") == 202,
            f"status {pause.get('cancel_status')}",
        )
    else:
        check(full_cancel, "the cancelled full run paused", False, "no pause")

    check(
        full_cancel,
        "the cancelled full run ends as cancelled",
        (full_cancel.get("terminal") or {}).get("status") == "cancelled",
        json.dumps(full_cancel.get("terminal")),
    )
    check(
        full_cancel,
        "the cancelled full run never ran the write tool",
        all(call["name"] not in WRITE_TOOLS for call in full_cancel["mcp_executed"]),
        json.dumps(full_cancel["mcp_executed"]),
    )


def _print_report(record: dict[str, Any]) -> None:
    """Print what each run carried over the contract."""
    for run in record["runs"]:
        print(f"\n=== {run['run_id']} ({run['mode']}, {run['agent']}) ===")
        print(f"create: {run['create_status']}")
        print(f"tools: {sorted(tool['name'] for tool in run['exposed_tools'])}")

        for line in render_blocks(run.get("blocks", [])):
            print(line)

        for pause in run["pauses"]:
            print(f"pause: {json.dumps(pause['pending'])}")
            if "resume_status" in pause:
                print(
                    f"  resume {pause['resume_status']} "
                    f"{json.dumps(pause.get('decisions'))}"
                )
            if "cancel_status" in pause:
                print(f"  cancel {pause['cancel_status']}")

        if run.get("cancel_status") is not None:
            print(f"cancel: {run['cancel_status']}")

        print(f"terminal: {json.dumps(run.get('terminal'))}")
        print(f"mcp calls: {json.dumps(run.get('mcp_executed'))}")
        print(f"answer: {(run.get('content') or '').strip()[:200]}")

        for item in run["checks"]:
            print(f"  [{'ok' if item['ok'] else 'FAILED'}] {item['name']}")

    for item in record["checks"]:
        print(f"[{'ok' if item['ok'] else 'FAILED'}] {item['name']}")


if __name__ == "__main__":
    raise SystemExit(main())
