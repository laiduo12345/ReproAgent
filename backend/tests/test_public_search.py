import asyncio
import gzip
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastmcp import Client
from fastmcp.exceptions import ToolError
import httpx

from reproagent.application.research_attempts import SavedPublicSources
from reproagent.domain.ports import RunContext, RunnerError
from reproagent.infrastructure.mcp.gateway import PolicyGuard, ToolGateway
from reproagent.infrastructure.mcp.research import create_research_server
from reproagent.infrastructure.search import public


URL = "https://manual.example.org:8443/library?q=csv"


def records(*addresses):
    return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 8443))
            for ip in addresses]


def response(body, **headers):
    return httpx.Response(200, stream=httpx.ByteStream(body), headers=headers)


class PublicFetchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dns = self.enterContext(patch.object(asyncio.get_running_loop(), "getaddrinfo",
                                                  return_value=records("8.8.8.8")))
        self.transport = self.enterContext(patch("httpx.AsyncHTTPTransport.handle_async_request"))

    async def test_forbidden_url_never_reaches_network(self):
        for url in (
            "http://example.org", "file:///tmp/a", "https://guest:secret@example.org",
            "https://@example.org", "https://example.org/?api_key=private", "https://example.org\\@evil.org",
            "https://localhost.", "https://example.org/ghp_12345678", "https://example.org/?token%3Dprivate",
            "https://example.org:0", "https://example.org:65536", "https://[::1", "https://localhost",
            "https://127.0.0.1", "https://169.254.169.254", "https://10.1.2.3", "https://100.64.0.1",
            "https://192.168.0.1", "https://192.0.2.1", "https://224.0.0.1", "https://240.0.0.1",
            "https://[::1]", "https://[::]", "https://[fc00::1]", "https://[fe80::1%25eth0]",
            "https://[::ffff:127.0.0.1]", "https://[2002:7f00:1::]", "https://[64:ff9b::7f00:1]",
        ):
            with self.subTest(url=url), self.assertRaises(RunnerError):
                await public.fetch_public_text(url)
        self.dns.assert_not_awaited()
        self.transport.assert_not_awaited()

    async def test_brave_key_only_reaches_pinned_search_endpoint(self):
        self.transport.return_value = response(b'{"web":{"results":[]}}')
        with patch.dict("os.environ", REPROAGENT_BRAVE_API_KEY="credential-fixture"):
            self.assertEqual(await public.CommunityResearch().search("parser", sources=("brave",), limit=1), [])
            request, = self.transport.await_args.args
            self.assertEqual(request.headers["X-Subscription-Token"], "credential-fixture")
            self.assertEqual(request.headers["Host"], "api.search.brave.com")
            self.assertEqual(request.extensions["sni_hostname"], "api.search.brave.com")
            self.assertNotIn("credential-fixture", str(request.url))
            with self.assertRaises(RunnerError):
                await public.fetch_public_text("https://example.org", brave_key="credential-fixture")
            self.transport.return_value = response(b"<main>docs</main>")
            await public.fetch_public_text(URL)
            request, = self.transport.await_args.args
            self.assertNotIn("X-Subscription-Token", request.headers)

    async def test_all_dns_answers_must_be_public(self):
        for addresses in ((), ("10.0.0.1",), ("8.8.8.8", "127.0.0.1"), ("8.8.8.8", "fe80::1")):
            self.dns.return_value = records(*addresses)
            with self.subTest(addresses=addresses), self.assertRaises(RunnerError):
                await public.fetch_public_text(URL)
        self.transport.assert_not_awaited()

    async def test_tls_name_and_authority_survive_ip_pinning_without_second_dns_lookup(self):
        self.dns.side_effect = [records("2606:4700:4700::1111"), records("127.0.0.1")]
        self.transport.return_value = response(gzip.compress(b"example"), **{"Content-Encoding": "gzip"})
        self.assertEqual(await public.fetch_public_text(URL), "example")
        self.dns.assert_awaited_once_with("manual.example.org", 8443, type=socket.SOCK_STREAM)
        request, = self.transport.await_args.args
        self.assertEqual(str(request.url), "https://[2606:4700:4700::1111]:8443/library?q=csv")
        self.assertEqual(request.extensions["sni_hostname"], "manual.example.org")
        self.assertEqual(request.headers["Host"], "manual.example.org:8443")
        for header in ("Cookie", "Authorization", "Proxy-Authorization"):
            self.assertNotIn(header, request.headers)

    async def test_no_redirect_to_intranet_or_http(self):
        for url in ("https://10.0.0.2/", "http://manual.example.org/", "https://next.example.org/"):
            self.transport.return_value = httpx.Response(302, headers={"Location": url})
            session = SimpleNamespace(run=lambda call: call(), entries={})
            source = SavedPublicSources(public.CommunityResearch(), session)
            with self.subTest(url=url), self.assertRaisesRegex(RunnerError, "public HTTPS|redirects"):
                await source.fetch(URL)
        self.assertEqual(self.transport.await_count, 1 + 1 + 6)

    async def test_compressed_and_wire_byte_limits_and_bad_gzip(self):
        oversized = b"a" * (public._MAX_BODY + 1)
        for body, encoding in ((oversized, "identity"), (gzip.compress(oversized), "gzip"),
                               (b"not gzip", "gzip"), (b"unknown", "br")):
            self.transport.return_value = response(body, **{"Content-Encoding": encoding})
            with self.subTest(encoding=encoding), self.assertRaises(RunnerError):
                await public.fetch_public_text(URL)

    async def test_dns_included_in_total_deadline(self):
        async def slow(*args, **kwargs):
            await asyncio.sleep(5)

        self.dns.side_effect = slow
        with patch.object(public, "_TIMEOUT", 0.01), self.assertRaises(RunnerError):
            await public.fetch_public_text(URL)
        self.transport.assert_not_awaited()

    async def test_mcp_slices_article_and_caches_distinct_pages(self):
        html = "<nav>menu</nav><main>abc <script>hidden</script>def <article>G.H ghi G.H</article></main>"
        self.transport.side_effect = lambda _: response(html.encode())
        entries = {}
        session = SimpleNamespace(run=lambda call: call(), entries=entries, save=entries.__setitem__)
        source = SavedPublicSources(public.CommunityResearch(), session)
        ctx = RunContext(task_id="t", run_id="r", emit_event=AsyncMock())
        server = create_research_server(source, AsyncMock(), readable_artifacts=frozenset(),
                                        gateway=ToolGateway(ctx, PolicyGuard("research")))
        async with Client(server) as client:
            async def page(**options):
                result = await client.call_tool("fetch_public", {"url": URL, **options})
                return result.data["excerpt"]

            self.assertEqual(await page(), "abc def G.H ghi G.H")
            self.assertEqual(await page(offset=4, length=3), "def")
            self.assertEqual(await page(search_term="g.h", offset=9), "G.H")
            self.assertEqual(await page(search_term="absent"), "")
            self.assertEqual(await page(offset=4, length=3), "def")
            self.assertEqual(self.transport.await_count, 4)
            for args in ({"offset": -1}, {"length": 0}, {"length": 6001}, {"search_term": "a" * 129}):
                with self.subTest(args=args), self.assertRaises(ToolError):
                    await page(**args)
            self.assertEqual(self.transport.await_count, 4)

    async def test_gateway_rejects_secrets_and_local_paths_before_dispatch(self):
        source = AsyncMock()
        source.search.return_value = []
        emit = AsyncMock()
        ctx = RunContext(task_id="t", run_id="r", emit_event=emit)
        server = create_research_server(source, Mock(), readable_artifacts=frozenset(),
                                        gateway=ToolGateway(ctx, PolicyGuard("research")))
        async with Client(server) as client:
            for query in ("debug /home/alice/private", r"C:\Users\alice", "password=private", "ghp_123456789",
                          "user@example.org", "Bearer private", "trace\nback", "x" * 513, "sk-test-12345"):
                with self.subTest(query=query), self.assertRaises(ToolError):
                    await client.call_tool("search_public", {"query": query})
            source.search.assert_not_awaited()
            self.assertTrue(all(c.args[0].message == "research search_public denied" for c in emit.await_args_list))
            query = "Flask-SocketIO token decoding error"
            await client.call_tool("search_public", {"query": query})
            source.search.assert_awaited_once_with(query, limit=8)
