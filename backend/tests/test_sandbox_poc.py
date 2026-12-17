"""M0 isolation, patch replay and cleanup regressions (stdlib unittest)."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from reproagent.infrastructure.sandbox import _probe, poc


class ControlPlaneTests(unittest.TestCase):
    def test_probe_refuses_direct_root_execution_before_writes(self):
        # The workload runs on Linux. Supply its full identity API even on Windows.
        with patch.object(_probe, "os") as identity, patch.object(Path, "write_text") as write:
            for uid, euid, gid, egid in ((0, 0, 0, 0), (10001, 0, 10001, 10001), (10001, 10001, 10001, 0)):
                with self.subTest(uid=uid, euid=euid, gid=gid, egid=egid):
                    identity.getuid.return_value = uid
                    identity.geteuid.return_value = euid
                    identity.getgid.return_value = gid
                    identity.getegid.return_value = egid
                    with self.assertRaisesRegex(RuntimeError, "sandbox UID/GID 10001"):
                        _probe.main()
                    write.assert_not_called()

    def test_docker_client_does_not_inherit_credentials_proxies_or_remote_host(self):
        with tempfile.TemporaryDirectory() as config:
            with patch.dict(os.environ, {
                "OPENAI_API_KEY": "test-only-secret", "HTTPS_PROXY": "http://test-only-proxy",
                "DOCKER_HOST": "tcp://test-only-remote:2375", "DOCKER_CONFIG": "/test-only-config",
            }), patch.object(poc.shutil, "which", return_value="/usr/bin/docker"):
                docker = poc.Docker(config)
                with patch.object(poc.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
                    docker.run("info")
            command = run.call_args.args[0]
            environment = run.call_args.kwargs["env"]
            self.assertIn("unix:///var/run/docker.sock", command)
            self.assertEqual(command[2], config)
            self.assertEqual(set(environment), {"PATH", "HOME", "REPROAGENT_POC_HOST_SECRET"})
            self.assertNotIn("test-only-secret", repr(command) + repr(environment))

    def test_missing_docker_produces_failed_evidence(self):
        with tempfile.TemporaryDirectory() as output:
            with patch.object(poc.sys, "platform", "linux"), patch.object(poc.shutil, "which", return_value=None):
                with self.assertRaisesRegex(poc.SandboxPocError, "Docker CLI is missing"):
                    poc.run_poc(Path(output))
            report = json.loads(next(Path(output).glob("*/result.json")).read_text())
            self.assertEqual(report["status"], "failed")
            self.assertFalse(report["cleanup"]["verified"])

    def test_windows_requires_wsl_before_running_docker(self):
        with tempfile.TemporaryDirectory() as output:
            with patch.object(poc.sys, "platform", "win32"), patch.object(poc.shutil, "which") as which:
                with self.assertRaisesRegex(poc.SandboxPocError, "Use Linux/WSL"):
                    poc.run_poc(Path(output))
            which.assert_not_called()


@unittest.skipUnless(
    os.environ.get("REPROAGENT_DOCKER_TESTS") == "1" and sys.platform == "linux",
    "Set REPROAGENT_DOCKER_TESTS=1 in Linux/WSL with the prepared Python image.",
)
class DockerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="reproagent-poc-test-")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.config = self.root / "docker-config"
        self.config.mkdir()
        self.docker = poc.Docker(str(self.config))

    def assert_clean(self):
        reports = list((self.root / "output").glob("*/result.json"))
        self.assertEqual(len(reports), 1)
        report = json.loads(reports[0].read_text())
        remaining = self.docker.run(
            "ps", "--all", "--quiet", "--filter", f"label={poc.LABEL}={report['run_id']}",
        ).stdout.strip()
        self.assertEqual(remaining, "")
        self.assertTrue(report["cleanup"]["verified"])
        return report

    def run_probe(self, code, *, timeout=30):
        probe = self.root / "probe.py"
        probe.write_text(code)
        with patch.object(poc, "PROBE_PATH", probe):
            return poc.run_poc(self.root / "output", timeout=timeout)

    def test_real_isolation_and_exported_patch_replay(self):
        # Include a real-looking host variable and a Docker proxy config that must not enter the container.
        client_home = self.root / "client-home"
        (client_home / ".docker").mkdir(parents=True)
        (client_home / ".docker" / "config.json").write_text(json.dumps({
            "proxies": {"default": {"httpsProxy": "http://test-only-proxy:3128"}},
        }))
        with patch.dict(os.environ, {
            "HOME": str(client_home), "OPENAI_API_KEY": "test-only-secret",
            "DOCKER_CONFIG": str(client_home / ".docker"),
        }):
            result = poc.run_poc(self.root / "output")
        self.assertEqual(result["status"], "passed")
        self.assertTrue(all(result["checks"].values()))
        report = self.assert_clean()
        self.assertEqual(report["runtime"]["workload_stdout"], "42\n")
        patch_path = self.root / "output" / result["run_id"] / "changes.patch"
        workspace = self.root / "replay"
        workspace.mkdir()
        (workspace / "answer.py").write_text("print(41)\n")
        (workspace / "removed.txt").write_text("baseline\n")
        git = shutil.which("git")
        self.assertIsNotNone(git, "Git is needed to verify exported patch compatibility.")
        subprocess.run([git, "apply", "--check", str(patch_path)], cwd=workspace, check=True)
        subprocess.run([git, "apply", str(patch_path)], cwd=workspace, check=True)
        self.assertEqual((workspace / "answer.py").read_text(), "print(42)\n")
        self.assertEqual((workspace / "created.txt").read_text(), "sandbox-only\n")
        self.assertFalse((workspace / "removed.txt").exists())
        self.assertNotIn("test-only-secret", json.dumps(report) + patch_path.read_text())

    def test_failed_workload_is_removed(self):
        with self.assertRaises(poc.SandboxPocError):
            self.run_probe("raise RuntimeError('intentional workload failure')")
        self.assertEqual(self.assert_clean()["status"], "failed")

    def test_timed_out_workload_is_killed_and_removed(self):
        with self.assertRaisesRegex(poc.SandboxPocError, "timed out"):
            self.run_probe("import time; time.sleep(60)", timeout=2)
        self.assertEqual(self.assert_clean()["status"], "failed")

    def test_missing_runtime_evidence_is_rejected_and_cleaned(self):
        with self.assertRaisesRegex(poc.SandboxPocError, "Incomplete runtime isolation evidence"):
            self.run_probe('print(\'{"checks": {}, "patch": "fake"}\')')
        self.assertEqual(self.assert_clean()["status"], "failed")

    def test_interrupt_after_creation_is_cleaned(self):
        original = poc.Docker.run

        def interrupt(client, *arguments, **kwargs):
            if arguments[0] == "start":
                raise KeyboardInterrupt
            return original(client, *arguments, **kwargs)

        with patch.object(poc.Docker, "run", interrupt):
            with self.assertRaisesRegex(poc.SandboxPocError, "Interrupted by user"):
                poc.run_poc(self.root / "output")
        self.assertEqual(self.assert_clean()["status"], "failed")

    def test_lost_create_acknowledgment_is_cleaned(self):
        original = poc.Docker.run

        def lose_ack(client, *arguments, **kwargs):
            result = original(client, *arguments, **kwargs)
            if arguments[0] == "create":
                raise subprocess.TimeoutExpired("docker create", 30)
            return result

        with patch.object(poc.Docker, "run", lose_ack):
            with self.assertRaisesRegex(poc.SandboxPocError, "timed out"):
                poc.run_poc(self.root / "output")
        self.assertEqual(self.assert_clean()["status"], "failed")

    def test_cleanup_failure_cannot_report_success(self):
        original = poc.Docker.run

        def fail_remove(client, *arguments, **kwargs):
            if arguments[0] == "rm":
                raise poc.SandboxPocError("intentional cleanup failure")
            return original(client, *arguments, **kwargs)

        try:
            with patch.object(poc.Docker, "run", fail_remove):
                with self.assertRaisesRegex(poc.SandboxPocError, "intentional cleanup failure"):
                    poc.run_poc(self.root / "output")
            report = json.loads(next((self.root / "output").glob("*/result.json")).read_text())
            self.assertEqual(report["status"], "failed")
            self.assertFalse(report["cleanup"]["verified"])
            self.assertIn("intentional cleanup failure", report["cleanup"]["error"])
        finally:
            # The injected daemon failure deliberately leaves this test's container behind.
            for result_path in (self.root / "output").glob("*/result.json"):
                run_id = json.loads(result_path.read_text())["run_id"]
                arguments = ("ps", "--all", "--quiet", "--filter", f"label={poc.LABEL}={run_id}")
                for container_id in self.docker.run(*arguments).stdout.split():
                    self.docker.run("rm", "--force", "--volumes", container_id)
                self.assertEqual(self.docker.run(*arguments).stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
