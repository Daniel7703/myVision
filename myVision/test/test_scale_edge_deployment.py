"""Tests for control-plane managed edge deployment transport."""

from __future__ import annotations

import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from myVision.scale.edge_deployment import (
    _MEDIA_UPLOAD_TIMEOUT_SECONDS,
    EdgeDeploymentArtifacts,
    EdgeDeploymentError,
    EdgeDeploymentManager,
    _collect_media_uploads,
    _create_runtime_overlay_archive,
    _default_runner,
    _default_runtime_root,
    _runtime_overlay_dockerfile,
    derive_control_plane_url,
)


def _artifacts(
    *,
    password: str | None = None,
    media_uploads: tuple[tuple[str, str], ...] = (),
) -> EdgeDeploymentArtifacts:
    return EdgeDeploymentArtifacts(
        node_id="edge-1",
        ssh_host="192.168.1.50",
        ssh_port=2222,
        username="deploy",
        identity_file="/root/.ssh/id_ed25519",
        password=password,
        remote_dir="/opt/frigate-edge/edge-1",
        config_yaml="deployment:\n  mode: edge-agent\n",
        compose_yaml="services: {}\n",
        control_plane_url="ws://192.168.1.10:5001/edge/connect",
        public_base_url=None,
        media_port=5002,
        image="ghcr.io/daniel7703/myvision:stable",
        media_uploads=media_uploads,
    )


def _write_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _make_runtime_root(base: Path) -> Path:
    root = base / "runtime"
    _write_file(root / "myVision" / "app.py", "print('app')\n")
    _write_file(root / "myVision" / "scale" / "edge_deployment.py", "# runtime\n")
    _write_file(root / "myVision" / "test" / "test_hidden.py", "assert False\n")
    _write_file(root / "myVision" / "__pycache__" / "app.cpython-311.pyc", "pyc")
    _write_file(root / "myVision" / "stale.pyc", "pyc")
    _write_file(root / "migrations" / "001_init.py", "# migration\n")
    _write_file(root / "web" / "dist" / "index.html", "<html></html>\n")
    _write_file(root / "web" / "dist" / "assets" / "app.js", "console.log(1);\n")
    _write_file(
        root / "web" / "dist" / "BASE_PATH" / "monacoeditorwork" / "worker.js",
        "self.onmessage = () => {};\n",
    )
    _write_file(
        root / "web" / "dist" / "BASE_PATH" / "ignored.txt",
        "ignored\n",
    )
    return root


class _EdgeDeploymentTestCase(unittest.TestCase):
    runtime_root: Path

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="edge-deploy-test-")
        self.addCleanup(temp.cleanup)
        self.runtime_root = _make_runtime_root(Path(temp.name))


class TestEdgeDeploymentAuth(_EdgeDeploymentTestCase):
    def test_password_authentication_uses_temporary_askpass(self) -> None:
        calls: list[tuple[list[str], dict[str, str] | None]] = []
        askpass_outputs: list[str] = []
        askpass_paths: list[str] = []

        def runner(
            args: list[str],
            timeout: float,
            env: dict[str, str] | None,
        ) -> tuple[int, str, str]:
            self._assert_isolated_known_hosts(args)
            calls.append((list(args), dict(env) if env is not None else None))
            if env is not None:
                askpass = env["SSH_ASKPASS"]
                askpass_paths.append(askpass)
                self.assertEqual(Path(askpass).stat().st_mode & 0o777, 0o700)
                output = subprocess.check_output(
                    [askpass],
                    env=env,
                    text=True,
                    timeout=timeout,
                )
                askpass_outputs.append(output)
            return 0, "", ""

        manager = EdgeDeploymentManager(
            runner=runner,
            ssh_binary="/usr/bin/ssh",
            scp_binary="/usr/bin/scp",
            runtime_root=self.runtime_root,
        )
        manager._run_remote_deployment(_artifacts(password="s3cret pass"))

        self.assertEqual(len(calls), 7)
        for args, env in calls:
            self.assertIsNotNone(env)
            assert env is not None
            self.assertEqual(args[args.index("-F") + 1], "/dev/null")
            self.assertEqual(env["SSH_ASKPASS_REQUIRE"], "force")
            self.assertIn("BatchMode=no", args)
            self.assertIn("PasswordAuthentication=yes", args)
            self.assertIn("PubkeyAuthentication=no", args)
            self.assertIn(
                "PreferredAuthentications=password,keyboard-interactive",
                args,
            )
            self.assertIn("NumberOfPasswordPrompts=1", args)
            self.assertNotIn("-i", args)
            self.assertNotIn("s3cret pass", " ".join(args))
        self.assertEqual(askpass_outputs, ["s3cret pass\n"] * 7)
        self.assertTrue(askpass_paths)
        self.assertFalse(Path(askpass_paths[0]).exists())

    def test_key_authentication_keeps_batch_mode_and_identity_file(self) -> None:
        calls: list[tuple[list[str], dict[str, str] | None]] = []

        def runner(
            args: list[str],
            timeout: float,
            env: dict[str, str] | None,
        ) -> tuple[int, str, str]:
            self._assert_isolated_known_hosts(args)
            calls.append((list(args), env))
            return 0, "", ""

        manager = EdgeDeploymentManager(
            runner=runner,
            ssh_binary="/usr/bin/ssh",
            scp_binary="/usr/bin/scp",
            runtime_root=self.runtime_root,
        )
        manager._run_remote_deployment(_artifacts())

        self.assertEqual(len(calls), 7)
        for args, env in calls:
            self.assertIsNone(env)
            self.assertEqual(args[args.index("-F") + 1], "/dev/null")
            self.assertIn("BatchMode=yes", args)
            self.assertNotIn("PasswordAuthentication=yes", args)
            self.assertNotIn("PubkeyAuthentication=no", args)
            index = args.index("-i")
            self.assertEqual(args[index + 1], "/root/.ssh/id_ed25519")

    def _assert_isolated_known_hosts(self, args: list[str]) -> None:
        self.assertIn("GlobalKnownHostsFile=/dev/null", args)
        known_hosts_arg = next(
            arg for arg in args if arg.startswith("UserKnownHostsFile=")
        )
        known_hosts_path = Path(known_hosts_arg.split("=", 1)[1])
        self.assertTrue(known_hosts_path.exists())
        self.assertEqual(known_hosts_path.stat().st_mode & 0o777, 0o600)

    def test_ssh_authentication_failure_is_reported(self) -> None:
        def runner(
            args: list[str],
            timeout: float,
            env: dict[str, str] | None,
        ) -> tuple[int, str, str]:
            return (
                255,
                "",
                "root@192.168.1.50: Permission denied (publickey,password).\n",
            )

        manager = EdgeDeploymentManager(
            runner=runner,
            ssh_binary="/usr/bin/ssh",
            scp_binary="/usr/bin/scp",
            runtime_root=self.runtime_root,
        )
        with self.assertRaises(EdgeDeploymentError) as context:
            manager._run_remote_deployment(_artifacts(password="wrong"))

        self.assertEqual(context.exception.code, "ssh_authentication_failed")
        self.assertIn("SSH authentication failed", context.exception.message)
        self.assertIn("Permission denied", context.exception.message)

    def test_default_runner_passes_environment_to_subprocess(self) -> None:
        returncode, stdout, stderr = _default_runner(
            [
                "/bin/sh",
                "-c",
                'printf "%s" "$SSH_ASKPASS_REQUIRE"',
            ],
            5.0,
            {"SSH_ASKPASS_REQUIRE": "force"},
        )
        self.assertEqual(returncode, 0)
        self.assertEqual(stdout, "force")
        self.assertEqual(stderr, "")

    def test_compose_start_uses_extended_timeout(self) -> None:
        timeouts: list[float] = []

        def runner(
            args: list[str],
            timeout: float,
            env: dict[str, str] | None,
        ) -> tuple[int, str, str]:
            timeouts.append(timeout)
            return 0, "", ""

        manager = EdgeDeploymentManager(
            runner=runner,
            ssh_binary="/usr/bin/ssh",
            scp_binary="/usr/bin/scp",
            runtime_root=self.runtime_root,
        )
        manager._run_remote_deployment(_artifacts())

        self.assertEqual(len(timeouts), 7)
        self.assertGreaterEqual(timeouts[2], 14400.0)
        self.assertGreaterEqual(timeouts[-1], 14400.0)
        self.assertGreater(timeouts[-1], timeouts[0])

    def test_derive_control_plane_url_replaces_loopback_with_peer_route(self) -> None:
        with patch(
            "myVision.scale.edge_deployment._local_address_for_peer",
            return_value="192.168.1.10",
        ) as resolve_local:
            derived = derive_control_plane_url(
                "http://127.0.0.1:5001/",
                peer_host="192.168.1.90",
                peer_port=22,
            )
        self.assertEqual(derived, "ws://192.168.1.10:5001/edge/connect")
        resolve_local.assert_called_once_with("192.168.1.90", 22)

    def test_derive_control_plane_url_keeps_non_loopback_request_host(self) -> None:
        with patch(
            "myVision.scale.edge_deployment._local_address_for_peer",
        ) as resolve_local:
            derived = derive_control_plane_url(
                "https://nvr.example.com/",
                peer_host="192.168.1.90",
                peer_port=22,
            )
        self.assertEqual(derived, "wss://nvr.example.com/edge/connect")
        resolve_local.assert_not_called()


class TestRuntimeOverlay(_EdgeDeploymentTestCase):
    def test_default_runtime_root_is_repository_root(self) -> None:
        runtime_root = _default_runtime_root()

        self.assertTrue((runtime_root / "myVision").is_dir())
        self.assertTrue((runtime_root / "migrations").is_dir())
        self.assertFalse((runtime_root / "myVision" / "myVision").exists())

    def test_runtime_overlay_archive_transforms_web_and_excludes_dev_files(
        self,
    ) -> None:
        archive_path = self.runtime_root.parent / "overlay.tar.gz"
        _create_runtime_overlay_archive(
            self.runtime_root,
            "ghcr.io/daniel7703/myvision:stable",
            archive_path,
        )

        self.assertEqual(archive_path.stat().st_mode & 0o777, 0o600)
        with tarfile.open(archive_path, "r:gz") as archive:
            names = set(archive.getnames())
            dockerfile = archive.extractfile("Dockerfile")
            assert dockerfile is not None
            dockerfile_text = dockerfile.read().decode("utf-8")

        self.assertIn("myVision/app.py", names)
        self.assertIn("myVision/scale/edge_deployment.py", names)
        self.assertIn("migrations/001_init.py", names)
        self.assertIn("web/index.html", names)
        self.assertIn("web/assets/app.js", names)
        self.assertIn("web/assets/worker.js", names)
        self.assertNotIn("web/BASE_PATH/ignored.txt", names)
        self.assertFalse(any("test_hidden" in name for name in names))
        self.assertFalse(any("__pycache__" in name for name in names))
        self.assertFalse(any(name.endswith(".pyc") for name in names))
        self.assertIn(
            "FROM ghcr.io/daniel7703/myvision:stable",
            dockerfile_text,
        )
        self.assertIn("COPY myVision /opt/frigate/myVision", dockerfile_text)
        self.assertIn("COPY migrations /opt/frigate/migrations", dockerfile_text)
        self.assertIn("COPY web /opt/frigate/web", dockerfile_text)

    def test_runtime_overlay_rejects_invalid_image_reference(self) -> None:
        with self.assertRaises(EdgeDeploymentError) as context:
            _runtime_overlay_dockerfile("bad image; rm -rf /")

        self.assertEqual(context.exception.code, "invalid_image")

    def test_runtime_overlay_requires_built_web_assets(self) -> None:
        empty_root = self.runtime_root.parent / "empty-runtime"
        (empty_root / "myVision").mkdir(parents=True)
        (empty_root / "migrations").mkdir()
        with self.assertRaises(EdgeDeploymentError) as context:
            _create_runtime_overlay_archive(
                empty_root,
                "ghcr.io/daniel7703/myvision:stable",
                self.runtime_root.parent / "unused.tar.gz",
            )

        self.assertEqual(context.exception.code, "runtime_overlay_unavailable")

    def test_remote_deployment_builds_overlay_image_and_cleans_up(self) -> None:
        calls: list[tuple[list[str], float]] = []

        def runner(
            args: list[str],
            timeout: float,
            env: dict[str, str] | None,
        ) -> tuple[int, str, str]:
            calls.append((list(args), timeout))
            return 0, "", ""

        manager = EdgeDeploymentManager(
            runner=runner,
            ssh_binary="/usr/bin/ssh",
            scp_binary="/usr/bin/scp",
            runtime_root=self.runtime_root,
        )
        manager._run_remote_deployment(_artifacts())

        mkdir_command = calls[0][0][-1]
        self.assertIn("mkdir -p", mkdir_command)
        self.assertIn(".runtime-build", mkdir_command)
        overlay_upload = calls[1][0]
        self.assertTrue(overlay_upload[-1].endswith("/.runtime-build.tar.gz"))
        build_args, build_timeout = calls[2]
        build_command = build_args[-1]
        self.assertGreaterEqual(build_timeout, 14400.0)
        self.assertIn("trap cleanup EXIT", build_command)
        self.assertIn("tar -xzf", build_command)
        self.assertIn("docker image inspect", build_command)
        self.assertIn("docker pull", build_command)
        self.assertIn("docker build --pull=false -t", build_command)
        self.assertIn("ghcr.io/daniel7703/myvision:stable", build_command)
        self.assertIn("rm -rf", build_command)
        compose_args, compose_timeout = calls[-1]
        self.assertIn("docker compose", compose_args[-1])
        self.assertGreaterEqual(compose_timeout, 14400.0)


class TestMediaUploads(_EdgeDeploymentTestCase):
    def test_collect_media_uploads_maps_local_files_and_ffconcat_references(
        self,
    ) -> None:
        from types import SimpleNamespace

        config_root = self.runtime_root.parent / "control-config"
        media_root = self.runtime_root.parent / "control-media"
        _write_file(
            config_root / ".local_video_loop" / "cam1" / "loop.ffconcat",
            "ffconcat version 1.0\n"
            "file '/media/frigate/cam1.mp4'\n"
            "file 'gap.mkv'\n"
            "file 'https://example.invalid/stream.m3u8'\n"
            "file '/media/frigate/missing.mp4'\n",
        )
        _write_file(config_root / ".local_video_loop" / "cam1" / "gap.mkv", "gap")
        _write_file(media_root / "cam1.mp4", "video")
        _write_file(media_root / "direct.mp4", "direct")
        _write_file(media_root / "disabled.mp4", "disabled")
        _write_file(media_root / "other-site.mp4", "other")

        def camera(site: str, path: str, enabled: bool = True) -> SimpleNamespace:
            return SimpleNamespace(
                enabled=enabled,
                site=site,
                ffmpeg=SimpleNamespace(
                    inputs=[SimpleNamespace(path=path)],
                ),
            )

        config = SimpleNamespace(
            cameras={
                "cam1": camera(
                    "site-a",
                    "/config/.local_video_loop/cam1/loop.ffconcat",
                ),
                "direct": camera("site-a", "/media/frigate/direct.mp4"),
                "disabled": camera(
                    "site-a",
                    "/media/frigate/disabled.mp4",
                    enabled=False,
                ),
                "other": camera("site-b", "/media/frigate/other-site.mp4"),
                "rtsp": camera("site-a", "rtsp://camera.invalid/stream"),
            }
        )
        node_config = SimpleNamespace(site="site-a")

        uploads = _collect_media_uploads(
            config,
            node_config,
            config_root=config_root,
            media_root=media_root,
        )

        filtered = _collect_media_uploads(
            config,
            node_config,
            config_root=config_root,
            media_root=media_root,
            owned_cameras=("direct",),
        )
        self.assertEqual(
            filtered,
            ((str(media_root / "direct.mp4"), "media/direct.mp4"),),
        )
        self.assertEqual(
            uploads,
            (
                (
                    str(config_root / ".local_video_loop" / "cam1" / "gap.mkv"),
                    "config/.local_video_loop/cam1/gap.mkv",
                ),
                (
                    str(config_root / ".local_video_loop" / "cam1" / "loop.ffconcat"),
                    "config/.local_video_loop/cam1/loop.ffconcat",
                ),
                (str(media_root / "cam1.mp4"), "media/cam1.mp4"),
                (str(media_root / "direct.mp4"), "media/direct.mp4"),
            ),
        )

    def test_remote_deployment_uploads_media_archive_only_when_needed(self) -> None:
        local_media = self.runtime_root.parent / "media.mp4"
        local_media.write_bytes(b"video-bytes")
        calls: list[tuple[list[str], float]] = []

        def runner(
            args: list[str],
            timeout: float,
            env: dict[str, str] | None,
        ) -> tuple[int, str, str]:
            calls.append((list(args), timeout))
            return 0, "", ""

        manager = EdgeDeploymentManager(
            runner=runner,
            ssh_binary="/usr/bin/ssh",
            scp_binary="/usr/bin/scp",
            runtime_root=self.runtime_root,
        )
        manager._run_remote_deployment(
            _artifacts(media_uploads=((str(local_media), "media/cam1.mp4"),))
        )

        self.assertEqual(len(calls), 9)
        upload_args, upload_timeout = calls[3]
        self.assertEqual(upload_args[0], "/usr/bin/scp")
        self.assertTrue(upload_args[-2].endswith("/media-uploads.tar"))
        self.assertTrue(upload_args[-1].endswith("/.media-uploads.tar"))
        self.assertGreaterEqual(upload_timeout, _MEDIA_UPLOAD_TIMEOUT_SECONDS)
        extract_args, extract_timeout = calls[4]
        self.assertEqual(extract_args[0], "/usr/bin/ssh")
        self.assertIn("tar -xf", extract_args[-1])
        self.assertIn("-C /opt/frigate-edge/edge-1", extract_args[-1])
        self.assertIn("rm -f", extract_args[-1])
        self.assertGreaterEqual(extract_timeout, _MEDIA_UPLOAD_TIMEOUT_SECONDS)
        compose_args, _ = calls[-1]
        self.assertIn("docker compose", compose_args[-1])

    def test_remote_deployment_without_media_keeps_seven_calls(self) -> None:
        calls: list[tuple[list[str], float]] = []

        def runner(
            args: list[str],
            timeout: float,
            env: dict[str, str] | None,
        ) -> tuple[int, str, str]:
            calls.append((list(args), timeout))
            return 0, "", ""

        manager = EdgeDeploymentManager(
            runner=runner,
            ssh_binary="/usr/bin/ssh",
            scp_binary="/usr/bin/scp",
            runtime_root=self.runtime_root,
        )
        manager._run_remote_deployment(_artifacts())

        self.assertEqual(len(calls), 7)


if __name__ == "__main__":
    unittest.main()
