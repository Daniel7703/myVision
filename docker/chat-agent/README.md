# Frigate chat agent sidecar

An optional container that runs [openjiuwen](https://pypi.org/project/openjiuwen/)
agents for the Frigate chat window. Frigate keeps its own image and its own
dependencies: this image carries the agent framework, and Frigate talks to it
over a small HTTP contract while exposing its chat and memory tools over MCP.

Nothing in Frigate requires this container. When it is not configured, chat uses
the built-in tool loop and behaves exactly as before.

## Why a separate image

openjiuwen 0.1.22 pulls about 155 MB of wheels and pins versions that conflict
with the Frigate image (`numpy`, `anyio`, `filelock`). It also builds a
process-wide runner when it is imported. Running it in its own container keeps
both problems out of the main image.

## Build

The build context is this directory, so the whole repository is not sent to the
daemon:

```bash
docker build --tag frigate-chat-agent:local docker/chat-agent
```

## Run

```bash
docker run --rm --name frigate-chat-agent \
  -p 8000:8000 \
  -v frigate-harness:/var/lib/frigate-harness \
  -v /path/to/frigate-config/chat_skills:/var/lib/frigate-harness/skills:ro \
  -e FRIGATE_HARNESS_MODEL_BASE_URL=https://api.deepseek.com \
  -e FRIGATE_HARNESS_MODEL_API_KEY=... \
  -e FRIGATE_HARNESS_MODEL_NAME=deepseek-chat \
  frigate-chat-agent:local
```

The checkpoint volume keeps paused runs across a restart of the container. The
skills mount must be a dedicated skills directory: never mount the Frigate
config root, which holds the JWT secret and the database. A directory that holds
`.jwt_secret` or a database file (`myVision.db` or the legacy
database filename) is refused for both the skills roots and the
checkpoint directory, and the gateway does not start.

`FRIGATE_HARNESS_SKILLS_DIRS` takes several roots, comma separated, and the
first root that holds a skill name wins. Put the user's skills first, so a
skill in `<config>/chat_skills` shadows a shipped one with the same name. The
skills that ship with Frigate live in `skills/` at the repository root, which is
not part of this build context: mount that directory too if the agent should be
able to use them.

Frigate sends the names of the skills a run may use with every run. The gateway
enables exactly those names, so a run never sees a skill Frigate did not
validate.

The agent can also create, update, and delete skills when an admin asks it to.
Frigate writes those skills under `<config>/chat_skills` and never writes the
shipped `skills/` directory. Mount the same user directory at the first path in
`FRIGATE_HARNESS_SKILLS_DIRS` so the sidecar sees a skill on the next run; the
mount can stay read only because Frigate performs the write. If the configured
sidecar path differs from the Frigate path, the tool result tells the operator
both paths so the mount can be corrected.

The create, update, and delete tools are write tools: read only mode does not
expose them, and full mode shows the approval prompt unless the operator
configured always allow. The admin role is still required when the tool runs.

### Network assumptions

- The sidecar must be able to reach the Frigate MCP endpoint, and nothing else
  in Frigate. Do not give it a route to the Frigate internal port: on the
  Docker network that port is equivalent to admin.
- The gateway itself has no authentication. Keep it on a private network and do
  not publish it to anything you do not trust. It only ever calls back into
  Frigate with the short-lived run token it was handed for that run.

## Environment

| Variable | Default | Meaning |
| --- | --- | --- |
| `FRIGATE_HARNESS_HOST` | `0.0.0.0` | Address the gateway listens on |
| `FRIGATE_HARNESS_PORT` | `8000` | Port the gateway listens on |
| `FRIGATE_HARNESS_CHECKPOINT_DIR` | `/var/lib/frigate-harness/checkpoints` | Where paused runs are stored. Must be an absolute path on a volume |
| `FRIGATE_HARNESS_SKILLS_DIRS` | `/var/lib/frigate-harness/skills` | Comma separated skill roots. The first root that holds a skill name wins |
| `FRIGATE_HARNESS_ENABLED_SKILLS` | empty | Comma separated skill names to enable. Empty enables every skill found in the skill roots |
| `FRIGATE_HARNESS_MODEL_BASE_URL` | unset | OpenAI compatible base URL |
| `FRIGATE_HARNESS_MODEL_API_KEY` | unset | Key for the model provider |
| `FRIGATE_HARNESS_MODEL_NAME` | unset | Model name |
| `FRIGATE_HARNESS_MAX_RUNS` | `200` | How many runs are kept in memory |
| `FRIGATE_HARNESS_STUB_MODEL` | unset | `1` answers from a script. Only for the smoke run and tests |

The model variables are required unless the stub model is on. The gateway still
starts without them and answers `503` with a readable reason, so a
misconfiguration shows up as "agent mode unavailable" instead of a crash loop.

myVision sends the Generative AI chat model with each run. A run-level model
takes precedence over the environment variables, so the model selected in the
chat window is the one that run uses. A run-level runtime replaces the
generation defaults for that run; myVision normally omits it, leaving the
gateway defaults in place. When a run sends neither, the gateway keeps using
the environment model and its own defaults. Model instances are cached by a
fingerprint that excludes the API key, so repeated runs against the same model
reuse the instance while a different model or key still gets its own. Keys are
never written to logs or checkpoints.

myVision only sends a run-level model for OpenAI-compatible chat providers. An
Azure OpenAI or native Gemini chat provider stays on the environment model.
The old `chat.harness.model` and `chat.harness.runtime` configuration fields are
ignored.

## Contract

Frigate defines the contract; the sidecar only implements it. A different agent
framework can be dropped in behind the same endpoints.

| Endpoint | Purpose |
| --- | --- |
| `GET /healthz` | `200` with `{"status": "ready", "instances": [...], "model": ...}` when the agents are built, `503` with a reason otherwise |
| `POST /v1/runs` | Create a run. Body: `run_id`, `conversation_id`, `agent` (`react` or `deep`), `mode` (`readonly` or `full`), `mcp_url`, `run_token`, `system_prompt`, `messages`, `enabled_skills`, `auto_approve`, optional `model`, optional `runtime`. Returns `201` with the run summary |
| `POST /v1/model/probe` | Build or reuse a model and send it a minimal request. Body: optional `model` and `runtime`. Returns `success`, `reachable`, `model`, `latency_ms`, and a readable `error` without echoing a key. It does not create a run or write a checkpoint |
| `GET /v1/runs/{run_id}` | Run summary: status, pending approval, terminal reason, last event sequence |
| `GET /v1/runs/{run_id}/events?after=N` | Newline delimited JSON events with `seq > N`. The stream ends when the run is quiescent: waiting for an approval decision, or ended |
| `POST /v1/runs/{run_id}/resume` | Body: `decisions`, a list of `call_id` and `decision` (`approve` or `deny`) pairs, one for every approval the run is paused on. Continues a paused run |
| `POST /v1/runs/{run_id}/cancel` | Cancel a run. A cancelled run can no longer be resumed |

Errors are `{"error": {"code": ..., "message": ...}}`. A run token is never
echoed back in a summary or an event.

Events: `run.started`, `block.start`, `block.delta`, `block.end`,
`content.delta`, `stats`, `approval_required`, `run.status`, `run.terminal`.
Block kinds are `plan`, `step`, `thought`, `tool`, `observation`, `memory`,
`skill`, `verify` and `error`, which are the kinds the chat window already
renders.

`mcp_url` and `run_token` may be omitted for a run that gets no tools.

`auto_approve` is a list of bare Frigate tool names the approval rail never pauses
on. Frigate sends the write tools the user has always allowed, so a call to one
of them runs without a pause. The MCP endpoint enforces the same rule on its own
side: a write tool call that was neither approved for this run nor always allowed
by the user comes back as an error result and never runs, so a harness that
skips the pause cannot write.

A run with tools asks the MCP endpoint which tools only read, and pauses on the
rest: a tool whose `annotations.readOnlyHint` is `true` never pauses, one that
says `false` always pauses, and a tool that says nothing counts as a write tool
in `full` mode and as a read tool in `readonly` mode.

`approval_required` carries the `call_id` the decision has to name, the bare
tool name in `tool`, and the `arguments` the call would run with. The run
summary repeats them as `pending`, so an approval can be rendered without
replaying the stream.

A paused run keeps its agent instance reserved, because the tool calls and the
framework state of the run stay attached to it. An approval that is never
answered therefore blocks that instance. Starting another run on the same agent
and mode supersedes the paused run: its approval can no longer be resumed, and
the new run takes the instance.

A tool call over MCP is bounded. The framework asks for no timeout of its own, so
the gateway gives every call 15 seconds: a call that times out reconnects the MCP
client once and tries again, and a second timeout reaches the model as a tool
error. Without the bound, a call on a connection that died while the run was
paused waits forever, and Frigate cancels the run after 30 seconds without an
event. If the framework cancels the call while it reconnects, the call ends as
cancelled and the model says so.

A resume keeps the connection the run opened before it paused, so a connection
that died in the meantime (a Frigate restart, a dropped connection) ends the
call that waits on it: the call hits the bound above, the result reaches the
model as cancelled or as a tool error, and the model says so. A request that
was paused across a Frigate restart has to be asked again.

## Smoke run

With a real model:

```bash
FRIGATE_HARNESS_MODEL_API_KEY=... \
FRIGATE_HARNESS_MODEL_BASE_URL=https://api.deepseek.com \
FRIGATE_HARNESS_MODEL_NAME=deepseek-chat \
python smoke/smoke_chat.py --spawn
```

Without a key or network access, using the scripted model:

```bash
python smoke/smoke_chat.py --spawn --stub
```

The script waits for `/healthz` to report ready, starts one tool-less run and
fails unless the run reaches a terminal `completed` event with a non-empty
answer. Against a gateway that is already running, pass `--url`.

### Approval smoke run

`smoke/smoke_approval.py` is the end to end check of the tool path. It starts
the Frigate MCP endpoint in its own process, starts the sidecar as a child
process with a real model, and follows four runs: a read-only run to completion,
a read-only run that is cancelled, a full permission run that pauses on a write
tool and is approved, and a full permission run that is cancelled while paused.
It fails unless the block tree, the arguments on the approval, the cancellation
and every terminal event match the contract.

```bash
DEEPSEEK_API_KEY=... \
HARNESS_PYTHON=/path/to/venv/bin/python \
.venv/bin/python docker/chat-agent/smoke/smoke_approval.py \
  --record /tmp/approval-record.json
```

It needs the Frigate environment, because the MCP endpoint is the real one, and
an interpreter that has openjiuwen installed for the sidecar (`HARNESS_PYTHON`
or `--harness-python`). A stub model never asks for a tool, so this run needs a
real model. `--record` writes the block trees and every check to a JSON file.

## Tests

```bash
python -m unittest discover -s tests -t .
```

The tests cover the contract with a fake driver and the frame mapping with
scripted frames. They need the dependencies from `requirements.txt` but no
model key.
