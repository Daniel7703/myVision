import argparse
import asyncio
import faulthandler
import multiprocessing as mp
import os
import signal
import sys
import threading

import ruamel.yaml
from pydantic import ValidationError

from myVision.app import FrigateApp
from myVision.config import FrigateConfig
from myVision.log import setup_logging
from myVision.util.config import find_config_file, warn_unknown_root_services


def main() -> None:
    # Fork this manager so the forkserver does not start until the first
    # worker process, after the config has applied environment_vars.
    manager = mp.get_context("fork").Manager()
    faulthandler.enable()

    # Setup the logging thread
    setup_logging(manager)

    # Warn about service labels that no longer match anything.
    warn_unknown_root_services()

    threading.current_thread().name = "myVision"
    stop_event = mp.Event()

    # send stop event on SIGINT
    signal.signal(signal.SIGINT, lambda sig, frame: stop_event.set())

    # Make sure we exit cleanly on SIGTERM.
    signal.signal(signal.SIGTERM, lambda sig, frame: sys.exit())

    # Parse the cli arguments.
    parser = argparse.ArgumentParser(
        prog="Frigate",
        description="An NVR with realtime local object detection for IP cameras.",
    )
    parser.add_argument("--validate-config", action="store_true")
    parser.add_argument(
        "--mode",
        choices=("all-in-one", "control-plane", "edge-agent"),
        default=None,
        help="Override deployment.mode from config or FRIGATE_DEPLOYMENT_MODE.",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Control-plane bind host (defaults to FRIGATE_API_HOST or 0.0.0.0).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Control-plane bind port (defaults to FRIGATE_API_PORT or 5001).",
    )
    parser.add_argument(
        "--edge-root",
        default=None,
        help="Edge-agent local state, media, and outbox directory.",
    )
    parser.add_argument("--node-id", default=None, help="Edge-agent node identifier.")
    parser.add_argument("--site-id", default=None, help="Edge-agent site identifier.")
    parser.add_argument(
        "--control-plane-url",
        default=None,
        help="Edge-agent control-plane WebSocket URL.",
    )
    args = parser.parse_args()

    # Load the configuration.
    try:
        config = FrigateConfig.load(install=True)
    except ValidationError as e:
        print("*************************************************************")
        print("*************************************************************")
        print("***    Your config file is not valid!                     ***")
        print("***    Please check the docs at                           ***")
        print("***    https://docs.frigate.video/configuration/          ***")
        print("*************************************************************")
        print("*************************************************************")
        print("***    Config Validation Errors                           ***")
        print("*************************************************************\n")
        # Attempt to get the original config file for line number tracking
        config_path = find_config_file()
        with open(config_path) as f:
            yaml_config = ruamel.yaml.YAML()
            yaml_config.preserve_quotes = True
            full_config = yaml_config.load(f)

        for error in e.errors():
            error_path = error["loc"]

            current = full_config
            line_number = "Unknown"
            last_line_number = "Unknown"

            try:
                for i, part in enumerate(error_path):
                    key: int | str = (
                        int(part) if isinstance(part, str) and part.isdigit() else part
                    )

                    if isinstance(current, ruamel.yaml.comments.CommentedMap):
                        current = current[key]
                    elif isinstance(current, list):
                        if isinstance(key, int):
                            current = current[key]

                    if hasattr(current, "lc"):
                        last_line_number = current.lc.line

                    if i == len(error_path) - 1:
                        if hasattr(current, "lc"):
                            line_number = current.lc.line
                        else:
                            line_number = last_line_number

            except Exception as traverse_error:
                print(f"Could not determine exact line number: {traverse_error}")

            if current != full_config:
                print(f"Line #  : {line_number}")
                print(f"Key     : {' -> '.join(map(str, error_path))}")
                print(f"Value   : {error.get('input', '-')}")
            print(f"Message : {error.get('msg', error.get('type', 'Unknown'))}\n")

        print("*************************************************************")
        print("***    End Config Validation Errors                       ***")
        print("*************************************************************")

        # force a non-zero exit code for config failures
        if args.validate_config:
            sys.exit(1)

        # attempt to start Frigate in recovery mode
        try:
            config = FrigateConfig.load(install=True, safe_load=True)
            print("Starting Frigate in safe mode.")
        except ValidationError:
            print("Unable to start Frigate in safe mode.")
            sys.exit(1)
    if args.validate_config:
        print("*************************************************************")
        print("*** Your config file is valid.                            ***")
        print("*************************************************************")
        sys.exit(0)

    from myVision.scale.entrypoints import resolve_deployment_mode

    override_mode = args.mode
    override_source = "cli" if override_mode else None
    if override_mode is None:
        environment_mode = os.environ.get("FRIGATE_DEPLOYMENT_MODE")
        if environment_mode and environment_mode.strip():
            override_mode = environment_mode.strip()
            override_source = "environment"
    mode = resolve_deployment_mode(config, args.mode)
    if mode.value == "control-plane":
        from myVision.scale.entrypoints import run_control_plane

        run_control_plane(
            config,
            host=args.host,
            port=args.port,
            override_mode=override_mode,
            override_source=override_source,
        )
        return
    if mode.value == "edge-agent":
        from myVision.scale.entrypoints import run_edge_agent

        asyncio.run(
            run_edge_agent(
                config,
                stop_event,
                root_dir=args.edge_root,
                node_id=args.node_id,
                site_id=args.site_id,
                control_plane_url=args.control_plane_url,
            )
        )
        return

    # Run the main application.
    FrigateApp(config, manager, stop_event).start()


if __name__ == "__main__":
    mp.set_forkserver_preload(
        [
            # Standard library and core dependencies
            "sqlite3",
            # Third-party libraries commonly used in Frigate
            "numpy",
            "cv2",
            "peewee",
            "zmq",
            "ruamel.yaml",
            # Frigate core modules
            "myVision.camera.maintainer",
        ]
    )
    mp.set_start_method("forkserver", force=True)
    main()
