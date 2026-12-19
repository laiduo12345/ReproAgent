"""Check the setup-only channel independently from downloads on a developer machine."""

import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from reproagent.application.verification import replay
from reproagent.domain.models import ExecutionScope
from reproagent.domain.ports import RunnerError, SandboxError
from reproagent.infrastructure.sandbox.docker_client import ProcessResult
from reproagent.infrastructure.sandbox.planning import probe_python
from reproagent.infrastructure.sandbox.preflight import EnvironmentUnsupported, wheel_requirements
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider
from reproagent.infrastructure.sandbox.wheels import WheelIndex, resolve_wheels

from test_environment_planning import ENV
from test_public_search import records


NAME = "sample-2.0-py3-none-any.whl"
URL = f"https://files.pythonhosted.org/packages/ab/12/23/{NAME}"
DIGEST = sha256(b"wheel").hexdigest()


def project(url=URL):
    return json.dumps({"files": [
        dict(filename="sample-2.0.tar.gz", url="https://example.org/source"),
        dict(filename=NAME, url=url, hashes={"sha256": DIGEST}, yanked=False),
    ]}).encode()


def streamed(index):
    contents = iter([b"changed", b"wheel"])

    async def read(url, *, sink=None, **kwargs):
        if sink is None:
            return index
        sink.write(next(contents))
        return b""
    return read


class ResolutionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.index = WheelIndex(self.root, None)
        self.fetch = self.enterContext(patch("reproagent.infrastructure.sandbox.wheels.fetch_public_bytes"))

    async def test_only_listed_binary_wheels_with_matching_hashes_are_frozen(self):
        self.fetch.side_effect = streamed(project())
        html = await self.index.index("sample")
        self.assertIn(DIGEST.encode(), html)
        self.assertNotIn(b"tar.gz", html)
        self.assertNotIn(b"https:", html)
        with self.assertRaisesRegex(EnvironmentUnsupported, "SHA-256"):
            await self.index.wheel(NAME)
        self.assertFalse((self.root / NAME).exists())
        self.assertEqual((await self.index.wheel(NAME)).read_bytes(), b"wheel")
        self.index.selected = {NAME: "0" * 64}
        with self.assertRaises(EnvironmentUnsupported):
            self.index.freeze(self.root / "frozen")
        self.index.selected = {NAME: DIGEST}
        if os.name == "posix":
            self.addCleanup(os.umask, os.umask(0o077))
        self.index.freeze(self.root / "frozen")
        self.assertEqual((self.root / "frozen" / NAME).read_bytes(), b"wheel")
        if os.name == "posix":
            self.assertEqual((self.root / "frozen").stat().st_mode & 0o777, 0o755)
            self.assertEqual((self.root / "frozen" / NAME).stat().st_mode & 0o777, 0o444)

    async def test_tuna_relative_links_keep_the_mirror_and_hash_boundary(self):
        index = WheelIndex(self.root, None, mirror=True)
        origin = "https://pypi.tuna.tsinghua.edu.cn"
        path = f"/packages/ab/12/23/{NAME}"
        self.fetch.side_effect = streamed(project("../.." + path))
        await index.index("sample")
        self.assertEqual(self.fetch.await_args.args[0], origin + "/simple/sample/")
        with self.assertRaisesRegex(EnvironmentUnsupported, "SHA-256"):
            await index.wheel(NAME)
        self.assertEqual((await index.wheel(NAME)).read_bytes(), b"wheel")
        self.assertEqual(self.fetch.await_args.args[0], origin + path)
        for bad in (URL, "//other.example.org" + path, "../.." + path + "?redirect=1"):
            self.fetch.side_effect = [project(bad)]
            with self.assertRaisesRegex(EnvironmentUnsupported, "Untrusted"):
                await index.index("sample")

    async def test_no_extra_hosts_credentials_source_requirements_or_partial_authorization(self):
        for url in (URL.replace("https:", "http:"), URL.replace("files.", "localhost@files."),
                    URL.replace("hosted.org", "hosted.org.example.net"), URL + "?user=foo",
                    URL.replace("files.pythonhosted.org", "169.254.169.254")):
            self.fetch.return_value = project(url)
            with self.subTest(url=url), self.assertRaises(EnvironmentUnsupported):
                await self.index.index("sample")
        for req in ("sample @ https://example.org/a.tar.gz", "sample; os_name=='nt'", "-r requirements.txt"):
            with self.assertRaises(EnvironmentUnsupported):
                wheel_requirements((req,))
        async with DockerSandboxProvider() as provider:
            provider._docker = AsyncMock()
            provider._docker.run.return_value = ProcessResult(1, b"", b"", False)
            with self.assertRaisesRegex(EnvironmentUnsupported, "not authorized"):
                await provider._image(ENV.model_copy(update={"base_image": "pypi.org/fake:1"}),
                                      ExecutionScope(setup_network_hosts=("pypi.org", "files.pythonhosted.org")))
            self.assertEqual(provider._docker.run.await_count, 1)
            with self.assertRaises(EnvironmentUnsupported):
                await provider.create(ENV, ExecutionScope(setup_network_hosts=("pypi.org",)), ttl_ms=10)
            self.assertEqual(provider._docker.run.await_count, 1)

    async def test_offline_misses_and_interruptions_never_fall_back_to_public_download(self):
        docker = AsyncMock()
        target = self.root / "wheels"
        with self.assertRaises(EnvironmentUnsupported):
            await resolve_wheels(docker, "image", "/usr/bin/python3", ("sample",), target, online=False, local=None)
        docker.run.assert_not_awaited()
        docker.run.side_effect = [TimeoutError(), ProcessResult(0, b"", b"", False)]
        with self.assertRaises(EnvironmentUnsupported):
            await resolve_wheels(docker, "image", "/usr/bin/python3", ("sample",), target, online=True, local=None)
        args = docker.run.await_args_list[0].args
        self.assertIn("--network=none", args)
        self.assertNotIn("--mount", args)
        self.assertEqual(docker.run.await_args.args, ("rm", "-f", args[args.index("--name") + 1]))
        self.assertFalse(target.exists())
        self.fetch.assert_not_called()

    async def test_revocation_between_index_and_wheel_blocks_second_request(self):
        owner = Mock(side_effect=[None, SandboxError("lease revoked")])
        index = WheelIndex(self.root, None, owner)
        self.fetch.return_value = project()
        reader = asyncio.StreamReader()
        for path in ("/simple/sample/", "/files/" + NAME):
            reader.feed_data(json.dumps(path).encode() + b"\n")
        reader.feed_eof()
        with self.assertRaisesRegex(SandboxError, "lease revoked"):
            await index.exchange(reader, AsyncMock(spec=asyncio.StreamWriter))
        self.assertEqual(self.fetch.await_count, 1)
        self.assertFalse((self.root / NAME).exists())

    async def test_missing_image_and_untrusted_interpreters_never_launch_replay(self):
        lock = {"interpreter": "/workspace/python", "version": "3.11.5"}
        with patch.object(replay, "host_command") as docker:
            with self.assertRaises(ValueError), replay.sandbox(self.root, "image", {}, lock):
                self.fail("Unexpected replay")
            docker.assert_not_called()
            docker.return_value = subprocess.CompletedProcess([], 1)
            with self.assertRaisesRegex(RuntimeError, "Load the recorded image"):
                replay.image_for(self.root, dict(image_digest="e"*64, image_archive_sha256=None))
            self.assertEqual(docker.call_count, 1)
            self.assertIn("inspect", docker.call_args.args[0])
        for path in ("/tmp/python3", "/deps/bin/python", "/usr/bin/../local/bin/python", "/workspace/python"):
            engine = AsyncMock()
            engine.run.return_value = ProcessResult(0, json.dumps(["3.11.5", [], path]).encode(), b"", False)
            with self.subTest(path=path), self.assertRaises(EnvironmentUnsupported):
                await probe_python(engine, "image")


class SetupNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_dns_and_redirects_block_dependency_downloads(self):
        with TemporaryDirectory() as root, patch("socket.getaddrinfo") as dns, patch(
            "httpx.AsyncHTTPTransport.handle_async_request"
        ) as transport:
            index = WheelIndex(Path(root), None)
            for address in ("127.0.0.1", "169.254.169.254", "10.1.2.3", "::1"):
                dns.return_value = records("1.1.1.1", address)
                with self.subTest(address=address), self.assertRaisesRegex(RunnerError, "non-public"):
                    await index.index("sample")
            transport.assert_not_called()
            dns.return_value = records("1.1.1.1")
            transport.return_value = httpx.Response(302, headers={"location": "https://10.0.0.1/"})
            with self.assertRaisesRegex(RunnerError, "redirects"):
                await index.index("sample")
            self.assertEqual(transport.await_count, 1)
