"""Host isolation and rollback tests. No account, live services or Docker required."""
import asyncio
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

if sys.platform != "linux":
    raise unittest.SkipTest("The host runtime runs on Linux or WSL 2.")

from reproagent.infrastructure.sandbox.bundled import PYTHON_TAG, bundled_id
from reproagent.infrastructure.sandbox.planning import EnvironmentPlanner
from reproagent.infrastructure.storage.database import migrate
from reproagent.launcher import bundle, host, remote
from reproagent.launcher.services import origins
from reproagent.launcher.state import (
    database, locked, new_state, occupied, read, recovery_target, save, snapshot, validate_data,
)


class PreflightTests(unittest.TestCase):
    def test_cli_and_socket_are_diagnosed_independently(self):
        for cli, socket, expected in ((None, True, (True, False)), ("/bin/docker", False, (False, True)),
                                      (None, False, (True, True))):
            with self.subTest(cli=cli, socket=socket), patch.dict(os.environ, WSL_DISTRO_NAME="Ubuntu"), \
                    patch.object(bundle.shutil, "which", return_value=cli), \
                    patch.object(Path, "is_socket", return_value=socket), patch.object(bundle, "docker") as call:
                with self.assertRaises(bundle.EngineOffline) as error:
                    bundle.engine()
                detail = str(error.exception)
                self.assertEqual(("找不到 Linux Docker CLI" in detail, "/var/run/docker.sock" in detail), expected)
                self.assertIn("WSL Integration 勾选 Ubuntu", detail)
                call.assert_not_called()

    def test_linux_guidance_does_not_require_desktop(self):
        with patch.dict(os.environ, WSL_DISTRO_NAME=""), patch.object(Path, "is_socket", return_value=False):
            with self.assertRaises(bundle.EngineOffline) as error:
                bundle.engine()
            self.assertIn("systemctl start docker", str(error.exception))
            self.assertNotIn("WSL Integration", str(error.exception))

    def test_permissions_and_timeouts_are_different(self):
        with patch.object(bundle.shutil, "which", return_value="/usr/bin/docker"), \
                patch.object(Path, "is_socket", return_value=True), patch.object(bundle.os, "access", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "无权访问") as denied:
                bundle.engine()
            self.assertNotIsInstance(denied.exception, bundle.EngineOffline)
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("docker", 10)):
            with self.assertRaisesRegex(bundle.EngineOffline, "响应超时"):
                bundle.docker("info")
        for error, message in (("permission denied", "无权访问"), ("Cannot connect", "无法连接")):
            with patch.object(subprocess, "run", return_value=Mock(returncode=1, stderr=error)):
                with self.assertRaisesRegex(RuntimeError, message):
                    bundle.docker("info")

    def test_backend_modes_and_limits(self):
        info = dict(OSType="linux", CgroupVersion="2", SecurityOptions=["name=seccomp"], MemoryLimit=True,
                    SwapLimit=True, CpuCfsQuota=True, PidsLimit=True)
        for field, value, detail in (("OSType", "windows", "Switch to Linux"), ("CgroupVersion", "1", "cgroup v2"),
                                     ("SecurityOptions", [], "seccomp"), ("MemoryLimit", False, "MemoryLimit")):
            with self.subTest(field=field), patch.object(bundle.shutil, "which", return_value="/bin/docker"), \
                    patch.object(Path, "is_socket", return_value=True), patch.object(bundle.os, "access", return_value=True), \
                    patch.object(bundle, "docker", return_value=json.dumps({**info, field: value})):
                with self.assertRaisesRegex(RuntimeError, detail):
                    bundle.engine()


class HostTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.old = {"generation": "old", "version": "0.1.0", "instance": "formal",
                    "build": "base", "tls": "", "port": 8020, "lan": ""}
        self.pointer = self.root / "active.json"
        save(self.pointer, self.old)
        self.db = database(self.root, self.old)
        self.version = migrate(self.db)

    def test_process_lock_excludes_other_launchers(self):
        path = self.root / "command.lock"
        with locked(path):
            self.assertTrue(occupied(path))
        self.assertFalse(occupied(path))

    def test_does_not_inherit_development_settings(self):
        directory = self.root / "releases/base"
        directory.mkdir(parents=True)
        save(directory / "release.json", {"images": {name: {"id": "fixture", "alias": name, "config_id": "local"}
                                                    for name in (PYTHON_TAG, bundle.INPUT_TAG)}})
        with patch.object(bundle, "image_id", return_value="local"), patch.dict(
                os.environ, REPROAGENT_MODEL_API_KEY="dev-only", HTTPS_PROXY="other",
                REPROAGENT_DB_PATH="/other/db", REPROAGENT_WINDOWS_VAULT_PYTHON="/other/python"):
            env = host.service_env(self.root, self.old)
        self.assertEqual(env["REPROAGENT_BUNDLED_PYTHON"], "local")
        self.assertEqual(env["REPROAGENT_INPUT_IMAGE"], "local")
        self.assertEqual(Path(env["REPROAGENT_DB_PATH"]), self.db)
        self.assertEqual(env["REPROAGENT_PUBLIC_ORIGINS"], "")
        self.assertEqual(Path(env["REPROAGENT_VAULT_DIR"]), self.root / "vault")
        for name in ("HTTPS_PROXY", "REPROAGENT_WINDOWS_VAULT_PYTHON", "REPROAGENT_MODEL_API_KEY"):
            self.assertNotIn(name, env)

    def test_port_conflict_chooses_another_local_address(self):
        with socket.socket() as listener:
            try:
                listener.bind(("127.0.0.1", 8020))
            except OSError:
                pass  # Another process already occupies the preferred port.
            self.assertNotEqual(host.port_for_new_instance(), 8020)

    def test_no_downgrade_or_upgrade_without_backup_space(self):
        with self.assertRaisesRegex(RuntimeError, "更高版本"):
            host.provision(self.root, self.root, {"version": "0.0.1"}, self.old)
        with patch.object(host.shutil, "disk_usage", return_value=Mock(free=0)):
            with self.assertRaisesRegex(RuntimeError, "空间"):
                host.provision(self.root, self.root, {"version": "1.0.0", "schema": self.version}, self.old)
        with self.assertRaisesRegex(RuntimeError, "超出"):
            host.provision(self.root, self.root, {"version": "1.0.0", "schema": 0}, self.old)
        self.assertEqual(read(self.pointer), self.old)

    def test_orphaned_data_is_never_replaced(self):
        self.db.unlink()
        with self.assertRaisesRegex(RuntimeError, "丢失"):
            host.up(self.root, self.root)
        self.assertFalse(self.db.exists())

    def test_sqlite_snapshot_includes_wal_and_preserves_artifacts(self):
        payload = self.db.parent / "artifacts" / "data.txt"
        payload.parent.mkdir()
        payload.write_bytes(b"abc")
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?,?)",
                       ("f" * 32, hashlib.sha256(b"abc").hexdigest(), 3, "text/plain", "artifacts/data.txt", 1))
            db.commit()
            new = new_state(self.root, self.old, "next", {"schema": self.version, "version": "0.2.0"}, "pub")
        self.assertEqual(new["instance"], "formal")
        copied = database(self.root, new)
        self.assertNotEqual(copied, self.db)
        (copied.parent / "artifacts/data.txt").write_bytes(b"def")
        with self.assertRaises(RuntimeError):
            validate_data(copied)
        self.assertEqual(payload.read_bytes(), b"abc")
        self.assertEqual(read(self.pointer), self.old)

    def test_backup_rejects_unrelated_files(self):
        (self.db.parent / "artifacts").mkdir()
        (self.db.parent / "artifacts" / "link").symlink_to(self.pointer)
        with self.assertRaises(ValueError):
            snapshot(self.db, self.root / "bad.sqlite3")

    def test_precommit_failure_restores_old_without_publishing(self):
        calls = []
        def start(home, state):
            calls.append(state["build"])
            if state["build"] == "next":
                raise RuntimeError("bad release")
            return home
        with patch.object(host, "launch", start), patch.object(host, "activate") as activate:
            with self.assertRaisesRegex(RuntimeError, "bad release"):
                host.transact(self.root, self.old, lambda: dict(self.old, build="next"))
        self.assertEqual(calls, ["next", "base"])
        activate.assert_called_once_with(self.root)
        self.assertEqual(read(self.pointer), self.old)

    def test_postcommit_failure_never_overwrites_new_history(self):
        after = dict(self.old, build="next", generation="new")
        with patch.object(host, "launch", return_value=self.root), patch.object(
                host, "activate", side_effect=RuntimeError("worker stopped")):
            with self.assertRaises(RuntimeError):
                host.transact(self.root, self.old, lambda: after)
        self.assertEqual(recovery_target(self.root), after)
        with patch.object(host, "launch", return_value=self.root) as launch, patch.object(host, "activate"):
            host.recover(self.root)
        launch.assert_called_once_with(self.root, after)
        self.assertFalse((self.root / "pending.json").exists())

    def test_interrupted_upgrade_is_conservative(self):
        save(self.root / "pending.json", {"before": self.old, "after": dict(self.old, build="next")})
        self.assertEqual(recovery_target(self.root), self.old)
        save(self.pointer, dict(self.old, build="unknown"))
        with self.assertRaises(RuntimeError):
            recovery_target(self.root)

    def test_distribution_signature_and_payload(self):
        key = Ed25519PrivateKey.generate()
        public = key.public_key().public_bytes_raw().hex()
        (self.root / "release.pub").write_text(public)
        for f in ("runtime", "tools", "web"):
            (self.root / f).mkdir()
        for f in ("reproagent", "images.tar.gz"):
            (self.root / f).write_bytes(b"safe")
        images = {tag: {"alias": f"reproagent-release/{kind}:" + "a"*16, "id": "sha256:" + "a"*64}
                  for tag, kind in ((PYTHON_TAG, "python"), (bundle.INPUT_TAG, "inputs"))}
        spec = {"version": "1.0.0", "arch": bundle.platform.machine(), "format": 1,
                "images": images, "files": dict(bundle.files(self.root))}
        raw = json.dumps(spec).encode()
        (self.root / "release.json").write_bytes(raw)
        (self.root / "release.sig").write_bytes(key.sign(raw))
        self.assertEqual(bundle.verify(self.root, public), spec)
        with self.assertRaises(ValueError):
            bundle.verify(self.root, "untrusted")
        (self.root / "images.tar.gz").write_bytes(b"damaged")
        with self.assertRaises(ValueError):
            bundle.verify(self.root, public)
        (self.root / "release.json").write_bytes(raw + b" ")
        with self.assertRaises(InvalidSignature):
            bundle.verify(self.root, public)

    def test_docker_stores_use_different_ids_for_the_same_signed_image(self):
        # 0.2.1 exported on Docker Desktop. A second engine reported the config digest.
        image = {
            "alias": "reproagent-release/python:44cf1793efa7c7a4",
            "id": "sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64",
            "manifest_id": "sha256:1475c4f5b6bcb7d35e57661d6f5d7429ec4041275633c15f2b49350ac898276d",
            "config_id": "sha256:f4a31709c79ea38eafccf1234211e87d36625b5f9752d3df28319b43b48c0f23",
        }
        for field in ("id", "manifest_id", "config_id"):
            with self.subTest(field=field), patch.object(bundle, "engine"), patch.object(
                    bundle, "image_id", return_value=image[field]), patch.object(bundle, "docker") as docker, \
                    patch.object(subprocess, "run"):
                bundle.images(self.root, {"images": {PYTHON_TAG: image}})
                docker.assert_called_once()
                self.assertEqual(docker.call_args.args[0], "run")
                self.assertIn(image[field], docker.call_args.args)
        with patch.object(bundle, "image_id", side_effect=[None, image["config_id"]]), \
                patch.object(bundle, "engine"), patch.object(bundle, "docker") as docker, patch.object(subprocess, "run"):
            bundle.images(self.root, {"images": {PYTHON_TAG: image}})
            self.assertEqual(docker.call_args_list[0].args[:2], ("image", "load"))
            self.assertIn(image["config_id"], docker.call_args_list[1].args)
        with patch.object(bundle, "image_id", return_value=image["config_id"][:-1] + "4"):
            with self.assertRaisesRegex(RuntimeError, "标签冲突"):
                bundle.local_image(image)

    def test_no_import_over_conflicting_tag(self):
        with patch.object(bundle, "engine"), patch.object(bundle, "image_id", return_value="other"), patch.object(
                bundle, "docker") as docker:
            with self.assertRaises(RuntimeError):
                bundle.images(self.root, {"images": {PYTHON_TAG: {"id": "wanted", "alias": "private"}}})
            docker.assert_not_called()

    def test_only_pinned_official_tag_is_mapped(self):
        image = "sha256:" + "1" * 64
        with patch.dict(os.environ, REPROAGENT_BUNDLED_PYTHON=image):
            self.assertEqual(bundled_id(PYTHON_TAG), image)
            self.assertIsNone(bundled_id("python:3.11-slim-bookworm"))
            self.assertIsNone(bundled_id("unrelated/python:3.12-slim-bookworm"))
            docker = Mock()
            docker.run = AsyncMock(return_value=Mock(stdout=b""))
            docker.json = AsyncMock(return_value={"Id": image, "Os": "linux", "Config": {}})
            with patch("reproagent.infrastructure.sandbox.planning.probe_python",
                       new=AsyncMock(return_value=("3.12.1", (), "python"))):
                result = asyncio.run(EnvironmentPlanner(docker, None, None).inventory())
            self.assertEqual(result.images[0].tag, PYTHON_TAG)
            self.assertEqual(docker.json.await_args.args[-1], image)

    def test_tls_disable_retains_local_origin_and_trust(self):
        first = remote.issue(self.root, "192.168.1.10")
        second = remote.issue(self.root, "")
        def cert(name):
            return (self.root / "tls" / name / "root.crt").read_bytes()
        self.assertEqual(cert(first), cert(second))
        leaf = x509.load_pem_x509_certificate((self.root / "tls" / second / "server.pem").read_bytes())
        issuer = x509.load_pem_x509_certificate(cert(first))
        self.assertEqual(leaf.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value.key_identifier,
                         issuer.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value.digest)
        leaf.verify_directly_issued_by(x509.load_pem_x509_certificate(cert(first)))
        self.assertEqual(origins(dict(self.old, tls=second)), "https://127.0.0.1:8020")
        for invalid in ("0.0.0.0", "8.8.8.8", "127.0.0.1", "example.org"):
            with self.assertRaises(ValueError):
                remote.private_ip(invalid)
