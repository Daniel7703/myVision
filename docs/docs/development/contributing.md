---
id: contributing
title: Contributing To The Main Code Base
---

## Getting the source

### Core, Web, Docker, and Documentation

This repository holds the main Frigate application and all of its dependencies.

Fork [blakeblackshear/frigate](https://github.com/blakeblackshear/frigate.git) to your own GitHub profile, then clone the forked repo to your local machine.

From here, follow the guides for:

- [Core](#core)
- [Web Interface](#web-interface)
- [Documentation](#documentation)

### Frigate Home Assistant App

This repository holds the Home Assistant App, for use with Home Assistant OS and compatible installations. It is the piece that allows you to run Frigate from your Home Assistant Supervisor tab.

Fork [blakeblackshear/frigate-hass-addons](https://github.com/blakeblackshear/frigate-hass-addons) to your own Github profile, then clone the forked repo to your local machine.

### Frigate Home Assistant Integration

This repository holds the custom integration that allows your Home Assistant installation to automatically create entities for your Frigate instance, whether you are running Frigate as a standalone Docker container or as a [Home Assistant App](#frigate-home-assistant-app).

Fork [blakeblackshear/frigate-hass-integration](https://github.com/blakeblackshear/frigate-hass-integration) to your own GitHub profile, then clone the forked repo to your local machine.

## Core

### Prerequisites

- GNU make
- Docker (including buildx plugin)
- An extra detector (Coral, OpenVINO, etc.) is optional but recommended to simulate real world performance.

:::note

A Coral device can only be used by a single process at a time, so an extra Coral device is recommended if using a coral for development purposes.

:::

### Setup

#### 1. Open the repo with Visual Studio Code

Upon opening, you should be prompted to open the project in a remote container. This will build a container on top of the base Frigate container with all the development dependencies installed. This ensures everyone uses a consistent development environment without the need to install any dependencies on your host machine.

#### 2. Modify your local config file for testing

Place the file at `config/config.yml` in the root of the repo.

Here is an example, but modify for your needs:

```yaml
mqtt:
  host: mqtt

cameras:
  test:
    ffmpeg:
      inputs:
        - path: /media/frigate/car-stopping.mp4
          input_args: -re -stream_loop -1 -fflags +genpts
          roles:
            - detect
```

These input args tell ffmpeg to read the mp4 file in an infinite loop. You can use any valid ffmpeg input here.

#### 3. Gather some mp4 files for testing

Create and place these files in a `debug` folder in the root of the repo. This is also where recordings will be created if you enable them in your test config. Update your config from step 2 above to point at the right file. You can check the `docker-compose.yml` file in the repo to see how the volumes are mapped.

#### 4. Run Frigate from the command line

VS Code will start the Docker Compose file for you and open a terminal window connected to `frigate-dev`.

- Depending on what hardware you're developing on, you may need to amend `docker-compose.yml` in the project root to pass through a USB Coral or GPU for hardware acceleration.
- Run `python3 -m myVision` to start the backend.
- In a separate terminal window inside VS Code, change into the `web` directory and run `npm install && npm run dev` to start the frontend.

#### 5. Teardown

After closing VS Code, you may still have containers running. To close everything down, just run `docker-compose down -v` to cleanup all containers.

### Testing

See the [Testing And Regression Baseline](testing.md) guide for the layered
commands, deterministic fixture rules, failure diagnostics, and when the
regression baseline was last recorded.

#### Unit Tests

GitHub will execute unit tests on new PRs. You must ensure that all tests pass.

```shell
python3 -u -m myVision.test
```

For faster local iteration, run the grouped deterministic regression commands:

```shell
scripts/run-regression-tests.sh fast
scripts/run-regression-tests.sh fast-backend
scripts/run-regression-tests.sh fast-frontend
```

#### FFMPEG Hardware Acceleration

The following commands are used inside the container to ensure hardware acceleration is working properly.

**Raspberry Pi (64bit)**

This should show less than 50% CPU in top, and ~80% CPU without `-c:v h264_v4l2m2m`.

```shell
ffmpeg -c:v h264_v4l2m2m -re -stream_loop -1 -i https://streams.videolan.org/ffmpeg/incoming/720p60.mp4 -f rawvideo -pix_fmt yuv420p pipe: > /dev/null
```

**NVIDIA GPU**

```shell
ffmpeg -c:v h264_cuvid -re -stream_loop -1 -i https://streams.videolan.org/ffmpeg/incoming/720p60.mp4 -f rawvideo -pix_fmt yuv420p pipe: > /dev/null
```

**NVIDIA Jetson**

```shell
ffmpeg -c:v h264_nvmpi -re -stream_loop -1 -i https://streams.videolan.org/ffmpeg/incoming/720p60.mp4 -f rawvideo -pix_fmt yuv420p pipe: > /dev/null
```

**VAAPI**

```shell
ffmpeg -hwaccel vaapi -hwaccel_device /dev/dri/renderD128 -hwaccel_output_format yuv420p -re -stream_loop -1 -i https://streams.videolan.org/ffmpeg/incoming/720p60.mp4 -f rawvideo -pix_fmt yuv420p pipe: > /dev/null
```

**QSV**

```shell
ffmpeg -c:v h264_qsv -re -stream_loop -1 -i https://streams.videolan.org/ffmpeg/incoming/720p60.mp4 -f rawvideo -pix_fmt yuv420p pipe: > /dev/null
```

### Submitting a pull request

Code must be formatted, linted and type-tested. GitHub will run these checks on pull requests, so it is advised to run them yourself prior to opening.

**Formatting**

Install ruff into the repository virtual environment if needed:

```shell
uv pip install --python .venv/bin/python ruff
```

```shell
ruff format myVision migrations docker *.py
```

**Linting**

```shell
ruff check myVision migrations docker *.py
```

**MyPy Static Typing**

```shell
python3 -u -m mypy --config-file myVision/mypy.ini myVision
```

## Web Interface

### Prerequisites

- All [core](#core) prerequisites _or_ another running Frigate instance locally available
- Node.js 20

### Making changes

#### 1. Set up a Frigate instance

The Web UI requires an instance of Frigate to interact with for all of its data. You can either run an instance locally (recommended) or attach to a separate instance accessible on your network.

To run the local instance, follow the [core](#core) development instructions.

If you won't be making any changes to the Frigate HTTP API, you can attach the web development server to any Frigate instance on your network. Skip this step and go to [3a](#3a-run-the-development-server-against-a-non-local-instance).

#### 2. Install dependencies

```console
cd web && npm install
```

#### 3. Run the development server

```console
cd web && npm run dev
```

##### 3a. Run the development server against a non-local instance

To run the development server against a non-local instance, you will need to
replace the `localhost` values in `vite.config.ts` with the IP address of the
non-local backend server.

#### 4. Making changes

The Web UI is built using [Vite](https://vitejs.dev/), [Preact](https://preactjs.com), and [Tailwind CSS](https://tailwindcss.com).

Light guidelines and advice:

- Avoid adding more dependencies. The web UI intends to be lightweight and fast to load.
- Do not make large sweeping changes. [Open a discussion on GitHub](https://github.com/blakeblackshear/frigate/discussions/new) for any large or architectural ideas.
- Ensure `lint` passes. This command will ensure basic conformance to styles, applying as many automatic fixes as possible, including Prettier formatting.

```console
npm run lint
```

- Ensure the backend [unit tests](#unit-tests) pass. Your PR cannot be merged unless tests pass.

```shell
python3 -u -m myVision.test
```

- Ensure the end-to-end tests pass. They run in Playwright against a production build with mocked API data, so they don't need a running Frigate instance. Add or update tests in `web/e2e/specs/` when you change UI behavior. New bug fixes require a regression test and a recorded verification command/result (or explicit manual steps if automation is not possible), as described in the [testing guide](testing.md).

```console
# First-time setup
npx playwright install chromium

# Build the app and run all tests
npm run e2e:build && npm run e2e

# Or run the key regression specs with strict error checking
scripts/run-regression-tests.sh e2e
```

- Test in different browsers. Firefox, Chrome, and Safari all have different quirks that make them unique targets to interact with.

## Documentation

### Prerequisites

- Node.js 20

### Making changes

#### 1. Installation

```console
cd docs && npm install
```

#### 2. Local Development

```console
npm run start
```

This command starts a local development server and open up a browser window. Most changes are reflected live without having to restart the server.

The docs are built using [Docusaurus v3](https://docusaurus.io). Please refer to the Docusaurus docs for more information on how to modify Frigate's documentation.

#### 3. Build (optional)

```console
npm run build
```

This command generates static content into the `build` directory and can be served using any static contents hosting service.

## Official builds

Setup buildx for multiarch

```
docker buildx stop builder && docker buildx rm builder # <---- if existing
docker run --privileged --rm tonistiigi/binfmt --install all
docker buildx create --name builder --driver docker-container --driver-opt network=host --use
docker buildx inspect builder --bootstrap
make push
```

## Other

### Nginx

When testing nginx config changes from within the dev container, the following command can be used to copy and reload the config for testing without rebuilding the container:

```console
sudo cp docker/main/rootfs/usr/local/nginx/conf/* /usr/local/nginx/conf/ && sudo /usr/local/nginx/sbin/nginx -s reload
```

## Contributing translations of the Web UI

Frigate uses [Weblate](https://weblate.org) to manage translations of the Web UI. To contribute translation, sign up for an account at Weblate and navigate to the Frigate NVR project:

https://hosted.weblate.org/projects/frigate-nvr/

When translating, maintain the existing key structure while translating only the values. Ensure your translations maintain proper formatting, including any placeholder variables (like `{{example}}`).

The language switcher labels every supported language through the shared mapping in `web/src/lib/preferredLanguages.json`. Run `npm run i18n:check-languages` (also part of `npm run lint`) after changing the supported language list or the menu translations. The check requires a `menu.language` entry for every supported language in that language's own `common.json`. If a translation is not available yet, adding the English label is acceptable, and the check will keep reporting the gap. The settings page labels under `review.preferredLanguage` may fall back to English for languages other than English and Simplified Chinese; the check reports which languages use that fallback without failing.

### Config form enum labels

Configuration form select fields use `ui:options.enumI18nPrefix` in `web/src/components/config-form/section-configs/*.ts` to map enum values to labels under the top-level namespace in `views/settings.json`. For example, `record.export.chapters` uses the `recordExportChapters` prefix with keys `none`, `recording_segments`, and `review_items`.

- Add the prefix to both `en` and `zh-CN` locale files, and add translations for every supported language or keep the locale in `web/scripts/config-enum-i18n-allowlist.json` so it can fall back to English.
- `enumI18nOptional: true` keeps user-defined values raw when no translation exists. `enumI18nRaw: true` is an explicit opt-out for technical identifiers that should show their raw value.
- `SelectWidget` falls back to the English label when the current language is missing a key, and never exposes raw snake_case enum values for localized fields.
- `npm run i18n:check-enums` (also part of `npm run lint`) checks section config prefixes against the generated config schema snapshot, verifies English and Simplified Chinese keys match enum values, detects stale keys, and reports allowed fallback locales. When changing a Pydantic config enum, update the schema fixture with `PYTHONPATH=. .venv/bin/python web/e2e/fixtures/mock-data/generate-mock-data.py`, then add the rule and translations.

### OpenSpec changes and spec sync

User-visible behavior, APIs, configuration defaults, error handling, and UI states are tracked in OpenSpec.

- Before starting a large feature or behavior change, create or update an OpenSpec change under `openspec/changes/` and keep its `proposal.md`, `design.md`, `specs/`, and `tasks.md` coherent.
- Update task checkboxes as work is completed. Do not archive a change until all tasks are done, strict validation passes, and the relevant tests or build are green.
- Archive a completed change only after explicit confirmation from the owner. Archiving moves it to `openspec/changes/archive/` and syncs its delta specs into `openspec/specs/`.
- Emergency fixes may be implemented first, but must be followed by an OpenSpec change or main-spec update describing the new behavior. Do not leave behavior changes without traceability.
- If an active change disagrees with the main spec, update the change or main spec and record the decision in the change artifacts before merging.
- Run `scripts/check-openspec.sh` (use `--strict-archive` to fail on completed-but-unarchived changes) before merging. It strict-validates active changes and main specs and reports completed changes that still need archiving.

## Chat module boundaries

The chat backend is split by responsibility. Keep route handlers, persistence, attachments, streaming helpers, and tooling out of one monolithic module:

- `myVision/api/chat.py` owns FastAPI routes, auth dependencies, request/response encoding, and compatibility re-exports used by existing tests and callers.
- `myVision/chat/persistence.py` owns conversation, message, trace block, and pending approval database access and serialization. It must not import FastAPI.
- `myVision/chat/attachments.py` owns upload storage and attachment content access service calls.
- `myVision/chat/streaming.py` owns approval/tool result helpers and streaming orchestration helpers. Tool execution is injected so module-level tests can patch `myVision.api.chat._execute_tool_internal` without changing the helper module.
- `myVision/chat/schemas.py` owns shared request models, and `myVision/chat/tooling.py` owns tool catalog construction and registration wiring. Register new built-in implementations through `register_chat_tool_implementations` and keep their implementation functions in the route module when existing tests patch their dependencies there.

The frontend Chat page is a composition layer over focused hooks and components:

- `web/src/hooks/use-chat-attachments.ts` owns upload validation, upload progress/retry/removal, and object URL cleanup.
- `web/src/hooks/use-chat-stream.ts` owns the streaming request lifecycle, trace/reasoning/artifact callbacks, cancellation, and turn state.
- `web/src/hooks/use-chat-conversation.ts` owns conversation persistence/restore, messages, approval decisions, and always-allow state.
- `web/src/components/chat/ChatMessageList.tsx` renders messages, streaming output, reasoning blocks, approvals, errors, and notices. Reusable message/attachment behavior stays in the existing chat components.
- Pure validation and artifact merge helpers live in `web/src/utils/chatAttachments.ts` and `web/src/utils/chatStream.ts` so they can be covered by Node unit tests.

Keep API paths, streaming event shapes, attachment bindings, approval behavior, and conversation restoration unchanged when moving code across these boundaries. Add or update contract tests in `myVision/test/test_chat_module_boundaries.py` and the existing chat/attachment suites.
