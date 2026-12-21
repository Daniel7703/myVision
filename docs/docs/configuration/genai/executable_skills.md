---
id: executable_skills
title: Executable Skills
---

A skill whose front matter declares runtime capabilities is a process skill. Frigate starts the `run` entry point in the skill directory as its own process and speaks a versioned line protocol with it. A skill that declares no capabilities stays a prompt skill and behaves exactly as it does today.

A process skill is only started while the executable skill runtime is enabled. With the runtime disabled, no process skill is started and every prompt skill keeps working.

## The manifest

Three optional front matter fields extend `SKILL.md`:

| Field        | Meaning                                                                                                                                                       |
| ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `version`    | A version identifier of the skill, for example `"1.0.0"`. It is a quoted string of one to four numeric parts, with an optional pre-release and build suffix. |
| `capabilities` | A list of runtime capability names. A skill that declares at least one is a process skill.                                                                   |
| `parameters` | A list of typed parameters the skill accepts.                                                                                                                  |

Fields Frigate does not know are ignored, and an invalid declaration fails only that one skill, with a readable reason in the log and in the settings page.

### Capabilities

Each entry of `capabilities` is a capability name. The runtime enables only the capabilities that the manifest declares, that the skill declares when it becomes ready, and that the runtime itself supports. A request that asks for a capability outside that intersection is refused with a readable reason and never reaches the skill. A skill that shares no capability with the runtime is refused with a readable reason, so a process skill has to declare at least one capability the runtime supports.

`file_inputs` is the capability that lets a request grant files to a skill. A request that grants files has to ask for it.

### Parameters

Each entry of `parameters` declares:

- `name` (required): the key of the value, an identifier of letters, digits, `_` and `-`.
- `type` (required): one of `string`, `integer`, `number`, `boolean`, `array` and `object`.
- `required` (required): whether a value has to be provided.
- `description` (optional): what the parameter is for.
- `default` (optional): the value used when nothing was saved.
- `choices` (optional): the allowed values.
- `minimum` and `maximum` (optional, `integer` and `number` only): the allowed range.
- `min_length` and `max_length` (optional, `string` and `array` only): the allowed length.
- `items` (optional, `array` only): the type every entry has to have.

Saved values are validated against the declaration and sent with every request. A value that does not match its declaration is refused before the request reaches the skill, and the reason names the parameter, never the value.

### Saved values

An admin saves values for the parameters of a skill in the settings page. Frigate validates every value against the declaration first and then writes the set to `<user skills root>/.params/<skill name>.json`, one file per skill, through a temporary file and an atomic replace. A value that does not match its declaration is refused with a readable reason and nothing is written, and a failed write leaves the previous file, no temporary file and no empty directory behind.

- The values never go into `config.yml` and never into a skill directory, and the shipped `skills/` root is never written. The skill scan skips the store, so it is never read as a skill.
- A write merges over the values that are already saved, and a value of `null` removes the saved value of that parameter so its declared default applies again.
- Saved values are read again for every request, so a value reaches the skill with its next request. A value that no longer matches the declaration is refused with a readable reason instead of reaching the skill.
- No response and no log line carries a value. The audit record of a write holds the operator, the action, the skill name, the result and the size of the written file.
- A store file that cannot be read is never overwritten. Delete `<user skills root>/.params/<skill name>.json` to start over.

## The entry point

`<skill directory>/run` has to be a regular file with the executable bit and a shebang line, and it has to resolve inside the skill directory. The runtime starts it with:

- the skill directory as the working directory,
- an environment that holds only `PATH`, `LANG`, `LC_ALL` and `TZ`,
- no run token, no camera credentials, no config root path and no database connection.

The runtime applies a startup timeout, a per-request timeout and resource limits for address space, CPU time and file size. A skill that runs out of a timeout or a limit is stopped and reported with a readable reason. It is not restarted automatically, so a skill has to stay alive and answer every request it accepts.

## The protocol

Every protocol message is one line of JSON on standard output, and every message carries the protocol version in `protocol` as `major.minor`. The runtime speaks version `1.0` and accepts a skill that declares the same major version with a minor version it already knows. The version the skill declares is the version both sides use from then on, and a later message that carries another version is a protocol error.

Standard error, and every standard output line that is not a JSON object with a string `type`, is log output. Log output never interrupts protocol parsing and is never used as the result of a request. The runtime keeps a bounded summary of it and drops the rest.

A message that is a JSON object with a string `type` is validated strictly. A missing field, a field of the wrong type, an unknown event type or an oversized message is a protocol error: the runtime stops the skill with a readable reason and never uses the message as a result.

### Events the runtime sends

| `type`          | Fields                                             | Meaning                                                                              |
| --------------- | -------------------------------------------------- | ------------------------------------------------------------------------------------ |
| `request`       | `id`, `capabilities`, `parameters`, `input`, `inputs` | One request. `input` is the payload, `inputs` lists the staged files with `name` and `path`. |
| `input_granted` | `id`, `path`                                       | The path of an `input_request` may be read.                                          |
| `input_denied`  | `id`, `path`, `reason`                             | The path of an `input_request` may not be read, with a readable reason.              |
| `shutdown`      | none                                               | The runtime is stopping the skill.                                                   |

### Events the skill sends

| `type`           | Fields                                | Meaning                                                                       |
| ---------------- | ------------------------------------- | ----------------------------------------------------------------------------- |
| `ready`          | `protocol`, `capabilities`            | The skill is started and declares the capabilities it actually supports.      |
| `result`         | `id`, `output`                        | The answer to the request with that id.                                        |
| `error`          | `message`, optional `id`, `retryable` | A failure, with the request it belongs to and whether it can be retried.       |
| `stats`          | any                                   | Diagnostics only, never part of a result.                                      |
| `input_request`  | `id`, `path`                          | The skill asks to read a path.                                                 |

### One request at a time

The runtime keeps at most one request in flight per skill. A request that arrives while another one is in flight is dropped and the caller is told why. Nothing is queued and nothing is sent concurrently, so a skill never has to handle two requests at once.

### Errors

- `retryable: true`: the runtime sends the request again with a new id, once by default. When the retry cap is reached the caller gets a readable error and the skill keeps running.
- `retryable: false`, or no `retryable` field at all: the error is fatal. The runtime stops the skill, does not retry the request and reports the message.
- An `error` event that arrives while no request is in flight stops the skill with its message.
- An `error` or a `result` that names a request the runtime did not send is a protocol error.

### Reading paths

A skill may read its own skill directory and the files a request grants. The runtime answers an `input_request` with `input_granted` only when the path stays inside the skill directory or inside the input directory staged for the current request. Everything else is denied with a readable reason:

- a path that walks out with `..`,
- an absolute path outside the skill directory and the granted input directory,
- a path that resolves outside them, including through a symbolic link,
- another skill directory, the config root, the database and any credential.

Granted inputs are copies in a directory that belongs to one request, and the runtime removes that directory when the request ends, so an input never spreads access to anything else. A source inside the config root, inside a skills root or inside the staging root is never granted.

### Stats

`stats` events are recorded for diagnostics only. They are never part of a result, a missing or malformed `stats` event never fails a request, and the runtime keeps a bounded number of them.

## Boundaries and limits

- **No state.** A skill cannot change cameras, events, exports or the configuration. The only thing the runtime takes from a skill is the output of a `result` event.
- **No tools.** A capability that needs a tool call or a write has to go through the existing chat harness contract, including approval and camera filtering. The runtime offers no channel around it.
- **No credentials.** The environment of a skill process holds nothing but `PATH`, `LANG`, `LC_ALL` and `TZ`, and no path of Frigate is handed to it.
- **Process level isolation.** The runtime grants a skill nothing but its own directory and the inputs it stages, and it refuses every path outside them. It does not run a skill in a container or a namespace, so keep a skill narrow and treat its code as code that runs next to Frigate.
- **Conservative failure handling.** An unlabelled error is fatal, a protocol error or a timeout stops the skill, and a stopped skill is not restarted within the lifetime of the runtime.

## Chat tools

While the executable skill runtime is enabled, every enabled process skill reaches the agent as one read-only chat tool named `skill_<name>`, next to the tools of the chat registry. A prompt skill never becomes a tool.

- **One argument.** The tool takes a single `input` object and answers with the output of the skill. It has no camera argument, no file argument and no way to name a path.
- **The gate of an ordinary tool call.** The call travels the path of every other tool call, so the run token, the camera filter and the approval gate still apply. A skill tool is a read tool, so it never pauses for approval.
- **No granted file and no capability.** A call that comes from the agent grants no input file and asks for no capability, so a skill reached this way reads only its own directory and the `input` argument.
- **Declared defaults and saved values.** A request carries the saved value of every parameter an admin saved, and the declared default of every other parameter.
- **The switch.** `chat.skills.runtime.enabled` turns the runtime on and is off by default. `chat.skills.enabled` selects process skills the way it selects prompt skills, so an empty list allows every installed skill.
- **Names that cannot be a tool.** A skill whose name cannot be part of a tool name, or whose tool name would shadow a chat tool, is not exposed, and the registry information reports a readable reason.

## Example skill

The skill below reads every file a request grants and answers with the line count and the first lines of each file. Save it as `<config>/chat_skills/file-digest/SKILL.md`:

```md title="chat_skills/file-digest/SKILL.md"
---
name: file-digest
description: Report the size and the first lines of the files a request grants. Use it when the user asks what an exported clip sidecar or a log file holds.
version: "1.0.0"
capabilities:
  - file_inputs
parameters:
  - name: max_lines
    type: integer
    required: false
    default: 5
    minimum: 1
    maximum: 50
---

# File digest

Read every input the request grants and answer with its line count and its first lines.
```

Its entry point, saved next to it as `<config>/chat_skills/file-digest/run` and made executable with `chmod +x`:

```python title="chat_skills/file-digest/run"
#!/usr/bin/env python3
"""Report what the files a request grants hold."""

import json
import sys

PROTOCOL = "1.0"
CAPABILITIES = ["file_inputs"]


def send(payload):
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def receive():
    line = sys.stdin.readline()

    if not line:
        raise SystemExit(0)

    return json.loads(line)


def read_inputs(inputs, max_lines):
    files = []

    for entry in inputs:
        with open(entry["path"], encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()

        files.append(
            {
                "name": entry["name"],
                "lines": len(lines),
                "head": lines[:max_lines],
            }
        )

    return files


def main():
    send({"protocol": PROTOCOL, "type": "ready", "capabilities": CAPABILITIES})

    while True:
        event = receive()

        if event["type"] == "shutdown":
            return

        if event["type"] != "request":
            continue

        parameters = event.get("parameters", {})

        try:
            files = read_inputs(
                event["inputs"], parameters.get("max_lines", 5)
            )
        except OSError:
            send(
                {
                    "protocol": PROTOCOL,
                    "type": "error",
                    "id": event["id"],
                    "message": "an input file could not be read",
                    "retryable": False,
                }
            )
            continue

        send(
            {
                "protocol": PROTOCOL,
                "type": "result",
                "id": event["id"],
                "output": {"files": files},
            }
        )


main()
```
