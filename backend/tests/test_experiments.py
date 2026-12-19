"""Control-plane checks and opt-in Docker coverage for approved v2 experiments."""

import asyncio
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from reproagent.application.agents.execution import ExecutionAgent
from reproagent.infrastructure.storage.live_budget import live_session
from reproagent.infrastructure.search.public import SourceNotFound, _read_body
from reproagent.application.verification.replay import check_locks, installation
from reproagent.domain.models import EnvironmentSpec, ExecutionScope, ExperimentPolicy
from reproagent.domain.ports import ApprovalRevisionRequired, DownloadUsage, SandboxError, WorkspaceInputError
from reproagent.infrastructure.sandbox.experiment import checked_archive, lock_environment
from reproagent.infrastructure.sandbox.gateway import PackageBroker
from reproagent.infrastructure.sandbox.preflight import EnvironmentUnsupported
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider, workspace_path


SPEC = EnvironmentSpec(base_image="python:3.11-slim-bookworm", python_version="3.11",
                       cpu_millicores=1000, memory_bytes=1024**3)


def archive(name="run.py", *, link=False):
    out = BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        entry = tarfile.TarInfo(name)
        if link:
            entry.type, entry.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tar.addfile(entry)
    return out.getvalue()


class Controls(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.owner = Mock()
        self.broker = PackageBroker(None, None, ExperimentPolicy(sources=("pypi",), max_requests=1,
                                    max_bytes=100), self.root, None, self.owner, "amd64")

    def test_policy_does_not_change_legacy_json_or_accept_secrets(self):
        self.assertNotIn("experiment", ExecutionScope(setup_network_hosts=("docker.io",)).model_dump())
        self.assertNotIn("fixed_dependencies", SPEC.model_dump())
        for name in ("PYTHONPATH", "API_KEY", "PATH", "LD_PRELOAD", "SESSION_TOKEN"):
            with self.assertRaises(ValueError):
                ExperimentPolicy(variables=(name,))
        for options in (dict(sources=("arbitrary",)), dict(max_bytes=(8 << 30)+1), dict(max_requests=2049), dict(max_seconds=3601)):
            with self.assertRaises(ValueError):
                ExperimentPolicy(**options)

    async def test_gateway_distinguishes_not_found_timeout_and_upstream_failure(self):
        for error, status in ((SourceNotFound(), 404), (TimeoutError(), 504),
                              (EnvironmentUnsupported("bad digest"), 502)):
            reader = asyncio.StreamReader()
            reader.feed_data(b'"ready"\n"/simple/demo/"\n')
            reader.feed_eof()
            writer = Mock(drain=AsyncMock())
            self.broker.get = AsyncMock(side_effect=error)
            await self.broker.exchange(reader, writer)
            writer.write.assert_called_once_with(f"-{status}\n".encode())

    async def test_download_approval_keeps_same_transfer_and_partial_failure_is_charged(self):
        name = "sample-1.0-py3-none-any.whl"
        self.broker.index.sources[name] = ("https://example.org/path", sha256(b"x" * 160).hexdigest())
        approved = AsyncMock()
        calls = []

        async def transfer(url, *, sink, limit, progress, **kwargs):
            calls.append(url)

            async def chunks():
                yield b"x" * 80
                self.assertEqual(sink.tell(), 80)
                yield b"x" * 80

            response = SimpleNamespace(is_redirect=False, status_code=200, is_client_error=False,
                                       is_success=True, headers={}, aiter_raw=chunks)
            return await _read_body(response, limit, sink=sink, progress=progress)

        with live_session(approved), patch("reproagent.infrastructure.sandbox.gateway.fetch_public_bytes", transfer):
            file = await self.broker.get("/files/" + name)
            self.assertEqual(file.stat().st_size, 160)
            self.assertEqual(len(calls), 1)
            approved.assert_awaited_once_with("download_bytes", 100, 200)
            self.assertEqual(self.broker.usage.size, 160)

            async def interrupted(url, *, sink, progress, **kwargs):
                await progress(10)
                sink.write(b"unfinished")
                raise TimeoutError

            file.unlink()
            with patch("reproagent.infrastructure.sandbox.gateway.fetch_public_bytes", interrupted):
                with self.assertRaises(TimeoutError):
                    await self.broker.get("/files/" + name)
            approved.assert_awaited_with("download_requests", 1, 2)
            self.assertEqual(self.broker.usage.size, 170)
            self.assertFalse(file.exists())
            self.assertFalse(list(self.root.glob("*.part")))

    async def test_no_forwarding_and_no_unapproved_downloads(self):
        with patch("reproagent.infrastructure.sandbox.gateway.fetch_public_bytes") as fetch:
            for path in ("http://localhost/", "/files/local-1-py3-none-any.whl", "/simple/a/../b/",
                         "/simple/pip/?a=1", "/debian/dists/bookworm/InRelease"):
                self.assertEqual(await self.broker.get(path), b"")
            self.broker.policy = ExperimentPolicy()
            self.assertEqual(await self.broker.get("/simple/sample/"), b"")
            fetch.assert_not_called()

    async def test_source_version_preserves_reviewed_origins(self):
        for policy, pypi, debian in (
            (ExperimentPolicy(sources=("pypi", "debian-bookworm")), "pypi.tuna.tsinghua.edu.cn", "mirrors.tuna.tsinghua.edu.cn"),
            (ExperimentPolicy(version=2, sources=("pypi", "debian-bookworm")), "pypi.org", "deb.debian.org"),
        ):
            broker = PackageBroker(AsyncMock(), "image", policy, self.root, None, self.owner, "amd64")
            with patch("reproagent.infrastructure.sandbox.gateway.fetch_public_bytes",
                       side_effect=[b'{"files":[]}', b"Origin: Debian\nCodename: bookworm\n"]) as fetch:
                await broker.get("/simple/example/")
                await broker.get("/debian/dists/bookworm/InRelease")
                self.assertEqual([call.args[0] for call in fetch.await_args_list], [
                    f"https://{pypi}/simple/example/", f"https://{debian}/debian/dists/bookworm/InRelease",
                ])
                self.assertIn("/usr/bin/gpgv", " ".join(broker.docker.run.await_args.args))

    async def test_download_cap_and_revocation(self):
        with patch("reproagent.infrastructure.sandbox.gateway.fetch_public_bytes", return_value=b'{"files":[]}') as fetch:
            await self.broker.get("/simple/example/")
            self.assertEqual(fetch.call_args.kwargs["limit"], 100)
            with self.assertRaises(EnvironmentUnsupported):
                await self.broker.get("/simple/example/")
            self.assertEqual(self.broker.usage.exhausted, "requests")
            fetch.assert_awaited_once()
        self.broker.usage = DownloadUsage()
        cancelled = asyncio.Event()

        async def transfer(*args, **kwargs):
            try:
                await asyncio.sleep(20)
            finally:
                cancelled.set()

        self.owner.side_effect = [None, SandboxError("lease lost")]
        with patch("reproagent.infrastructure.sandbox.gateway.fetch_public_bytes", transfer):
            with self.assertRaisesRegex(SandboxError, "lease lost"):
                await asyncio.wait_for(self.broker.get("/simple/pip/"), 3)
        self.assertTrue(cancelled.is_set())

    async def test_increase_requires_new_review_and_has_absolute_ceiling(self):
        agent = ExecutionAgent(Mock(), Mock(), Mock(), approvals=AsyncMock())
        agent._provider.download_usage.return_value = DownloadUsage(requests=1, exhausted="requests")
        context = SimpleNamespace(task_id="t", job_id="j", run_id="r", emit_event=AsyncMock())
        package = SimpleNamespace(execution_scope=ExecutionScope(experiment=self.broker.policy), content_hash="h")
        with self.assertRaises(ApprovalRevisionRequired):
            await agent._downloads(context, package)
        proposed = agent._approvals.request_approval.await_args.args[1].requested_scope.experiment
        self.assertEqual(proposed.max_requests, 2)
        self.assertEqual(package.execution_scope.experiment.max_requests, 1)
        package.execution_scope = ExecutionScope(experiment=ExperimentPolicy(max_requests=2048))
        with self.assertRaises(EnvironmentUnsupported):
            await agent._downloads(context, package)
        agent._approvals.request_approval.assert_awaited_once()

    def test_workspace_and_environment_are_verified_externally(self):
        for raw in (archive(link=True), archive("../outside")):
            with self.assertRaises(SandboxError):
                checked_archive(raw, workspace_path)
        box = SimpleNamespace(spec=SPEC.model_copy(update={"fixed_dependencies": ("six==1.17.0",)}),
                              broker=self.broker, initial=({}, {}), variables={}, image="sha256:" + "a"*64,
                              python="/usr/local/bin/python3.11", version="3.11.1")
        with self.assertRaises(EnvironmentUnsupported):
            lock_environment(box, ({"six": "1.16.0"}, {}), archive(), preparing=False)
        with self.assertRaises(EnvironmentUnsupported):
            lock_environment(box, ({"six": "1.17.0"}, {}), archive(), preparing=False)
        name = "six-1.17.0-py3-none-any.whl"
        data = b"approved"
        self.broker.downloads[name] = ("six", "1.17.0", sha256(data).hexdigest(), "pypi")
        (self.root / name).write_bytes(data)
        lock = lock_environment(box, ({"six": "1.17.0"}, {}), archive(), preparing=False)
        original = lock.model_dump(mode="json")
        altered = lock.model_copy(update={"files": ()})
        with self.assertRaisesRegex(ValueError, "Immutable"):
            check_locks({"baseline_lock_sha256": lock.digest, "candidate_lock_sha256": altered.digest},
                        original, altered.model_dump(mode="json"))
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            check_locks({"baseline_lock_sha256": "0"*64}, original, None)
        (self.root / name).write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            installation(lock.model_dump(), self.root)
        (self.root / name).unlink()
        with self.assertRaises(FileNotFoundError):
            installation(lock.model_dump(), self.root)


@unittest.skipUnless(os.getenv("REPROAGENT_DOCKER_TESTS") == "1", "Requires local Docker")
class Containers(unittest.IsolatedAsyncioTestCase):
    async def test_disposable_root_reset_offline_env_only_and_fresh_non_root(self):
        scope = ExecutionScope(experiment=ExperimentPolicy(variables=("APP_MODE",)))
        async with DockerSandboxProvider() as provider:
            sid = await provider.open_experiment(SPEC, scope, archive(), ttl_ms=120000)
            await provider.prepare_repair(sid, scope, ())
            probe = """import os, socket
assert os.getuid() == 0
assert os.statvfs("/workspace").f_flag & os.ST_RDONLY
assert os.path.isfile("run.py")
assert not os.path.exists('/oracle') and not os.path.exists('/var/run/docker.sock')
assert os.listdir('/sys/class/net') == ['lo']
assert open('/sys/fs/cgroup/pids.max').read().strip() == '128'
assert all(socket.socket().connect_ex((addr, 443)) != 0
           for addr in ('169.254.169.254','10.0.0.1','1.1.1.1'))
"""
            result = await provider.exec_cmd(sid, ("python", "-c", probe), timeout_ms=5000, repair=True)
            self.assertEqual(result.exit_code, 0, result.stderr)
            missing = await provider.exec_cmd(sid, ("pip", "install", "missing-wheel==0.0"),
                                              timeout_ms=15000, repair=True)
            self.assertNotEqual(missing.exit_code, 0)
            self.assertEqual(provider.download_usage().requests, 0)
            _, base = await provider.freeze_experiment(sid)
            await provider.destroy(sid)
            sid = await provider.create(SPEC, scope, ttl_ms=120000)
            snapshot = await provider.snapshot(sid)
            await provider.destroy(sid)
            sid = await provider.clone(snapshot, scope, ttl_ms=120000, repair=True)
            await provider.prepare_repair(sid, scope, ())
            with self.assertRaises(WorkspaceInputError):
                provider.configure_variable(sid, "PATH", "modified")
            provider.configure_variable(sid, "APP_MODE", "discard")
            await provider.exec_cmd(sid, ("touch", "outside"), timeout_ms=5000, repair=True)
            with self.assertRaisesRegex(WorkspaceInputError, "outside the authorized writable scope"):
                await provider.freeze_experiment(sid)
            sid = await provider.reset_experiment(sid)
            with self.assertRaisesRegex(EnvironmentUnsupported, "Provide a patch"):
                await provider.freeze_experiment(sid)
            provider.configure_variable(sid, "APP_MODE", "fixed")
            diff, lock = await provider.freeze_experiment(sid)
            self.assertFalse(diff)
            self.assertNotEqual(base.digest, lock.digest)
            candidate = await provider.snapshot(sid)
            await provider.destroy(sid)
            for snapshot_id, expected in ((candidate, "fixed"), (snapshot, None)):
                sid = await provider.clone(snapshot_id, ExecutionScope(), ttl_ms=120000)
                probe = f"""import os
assert os.getuid() == 10001
assert int(open('/proc/self/status').read().split('CapEff:')[1].split()[0], 16) == 0
assert os.getenv('APP_MODE') == {expected!r}
assert not os.path.exists('outside')
"""
                result = await provider.exec_cmd(sid, ("python", "-c", probe), timeout_ms=5000)
                self.assertEqual(result.exit_code, 0, result.stderr)
                await provider.destroy(sid)

    @unittest.skipUnless(os.getenv("REPROAGENT_PACKAGE_TESTS") == "1", "Requires authorized package downloads")
    async def test_live_install_resumes_in_same_container(self):
        scope = ExecutionScope(experiment=ExperimentPolicy(sources=("pypi",), max_requests=1, max_bytes=1024))
        approved = []

        async def confirm(key, previous, proposed):
            approved.append(key)
            await asyncio.sleep(0.1)

        with live_session(confirm) as gate:
            async with DockerSandboxProvider() as provider:
                gate.sandbox = provider
                sid = await provider.open_experiment(SPEC, scope, archive(), ttl_ms=180000)
                await provider.prepare_repair(sid, scope, ())
                result = await provider.exec_cmd(sid, ("pip", "install", "six==1.17.0"), timeout_ms=120000, repair=True)
                self.assertEqual(result.exit_code, 0, result.stderr)
                self.assertIn("download_requests", approved)
                self.assertIn("download_bytes", approved)
                self.assertEqual(provider.download_usage().requests, 2)
                await provider.destroy(sid)

    @unittest.skipUnless(os.getenv("REPROAGENT_PACKAGE_TESTS") == "1", "Requires authorized package downloads")
    async def test_online_wheel_and_debian_package_and_clean_rebuild(self):
        scope = ExecutionScope(experiment=ExperimentPolicy(sources=("pypi", "debian-bookworm")))
        async with DockerSandboxProvider() as provider:
            sid = await provider.open_experiment(SPEC, scope, archive(), ttl_ms=300000)
            await provider.prepare_repair(sid, scope, ())
            for command in ("pip install six==1.17.0", "pip uninstall -y six", "pip install six==1.16.0",
                            "apt-get update", "apt-get install -y hello", "apt-get remove -y hello",
                            "apt-get install -y hello"):
                result = await provider.exec_cmd(sid, tuple(command.split()), timeout_ms=120000, repair=True)
                self.assertEqual(result.exit_code, 0, result.stderr)
            _, lock = await provider.freeze_experiment(sid)
            self.assertEqual({item.name for item in lock.files}, {"hello", "six"})
            await provider.destroy(sid)
            sid = await provider.create(SPEC, scope, ttl_ms=120000)
            for command in (("hello",), ("python", "-c", "import six; assert six.__version__ == '1.16.0'")):
                result = await provider.exec_cmd(sid, command, timeout_ms=5000)
                self.assertEqual(result.exit_code, 0, result.stderr)
