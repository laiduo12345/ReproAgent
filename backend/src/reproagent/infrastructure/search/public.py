"""Bounded, credential-free HTTPS reads for public research and discussion imports."""

import asyncio
import gzip
from html.parser import HTMLParser
from io import BytesIO
from ipaddress import IPv6Address, ip_address, ip_network
from itertools import zip_longest
import json
from os import getenv
import re
import socket
import ssl
from urllib.parse import unquote, urlencode, urljoin, urlsplit
import zlib

import httpx

from reproagent.infrastructure.storage.live_budget import active_timeout
from reproagent.domain.ports import RunnerError

_MAX_BODY = 1024**2
_TIMEOUT = 30
_SIZE_ERROR = "Public source exceeded the response size limit"
_SENSITIVE = re.compile(
    r"(?i)(?:\bbearer\s+\S+|(?:authorization|api[-_ ]?key|token|secret|password|passwd|signature|cookie|credential)['\"]?\s*[:=]\s*\S+"
    r"|\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\w-]{6,}"
    r"|AKIA[A-Z0-9]{16}|eyJ[\w-]+\.[\w-]+\.[\w-]+|-----BEGIN .*KEY)"
)


def is_public_query(value: object) -> bool:
    """Only short technical keywords may leave via community search."""
    return bool(
        isinstance(value, str) and value.strip() and len(value) <= 512
        and not re.search(r"[\x00-\x1f\x7f\\]|\w@|/(?:home|Users|tmp|root|var|etc)/|(?:^|[\s=:('\"~])/|://|%[0-9a-fA-F]{2}", value)
        and not _SENSITIVE.search(value)
    )


def _public_address(value: str) -> bool:
    address = ip_address(value)
    if isinstance(address, IPv6Address):
        # Exclude scoped, translated and tunnel addresses, including on Python 3.12.
        if (address.scope_id or address.is_site_local or address.ipv4_mapped
                or address.sixtofour or address.teredo):
            return False
    elif address in ip_network("192.0.0.0/24"):
        return False
    return address.is_global and not address.is_multicast and not address.is_reserved


def is_public_documentation_url(value: object) -> bool:
    """Validate the URL without doing I/O. DNS is checked at connection time."""
    if not isinstance(value, str) or len(value) > 8192 or re.search(r"[\s\x00-\x1f\x7f\\]", value):
        return False
    try:
        target = urlsplit(value)
        if (target.scheme != "https" or not target.hostname or target.username is not None
                or "%" in target.netloc or target.port == 0 or target.netloc.endswith(":")):
            return False
        url = httpx.URL(value)
        host = url.raw_host.decode()
        if host != target.hostname.encode("idna").decode() or _SENSITIVE.search(unquote(value)):
            return False
        if ":" in host or re.fullmatch(r"[0-9.]+", host):
            return _public_address(host)
        host = host.rstrip(".")
        return "." in host and not host.endswith((".localhost", ".local", ".invalid"))
    except (ValueError, httpx.InvalidURL):
        return False


async def _resolve(host: str, port: int) -> str:
    records = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = [address[0] for _, _, _, _, address in records]
    if not addresses or not all(map(_public_address, addresses)):
        raise RunnerError("Public source resolved to a non-public address")
    return addresses[0]


def public_client(host: str, timeout: float) -> httpx.AsyncClient:
    """One connection per vetted origin. Never inherit a user's credentials or shell proxy."""
    proxy = getenv("REPROAGENT_PUBLIC_PROXY")
    if not proxy:
        return httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout)
    parsed = urlsplit(proxy)
    if (parsed.scheme != "http" or not parsed.hostname or not parsed.port or parsed.username is not None
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise RunnerError("REPROAGENT_PUBLIC_PROXY must be an HTTP proxy host and port without credentials")

    # httpcore uses the CONNECT target (our pinned IP) as the TLS name in a tunnel.
    # Keep the IP for CONNECT, but verify the original host just as in direct mode.
    class OriginTLS(ssl.SSLContext):
        def wrap_bio(self, incoming, outgoing, server_side=False, server_hostname=None, session=None):
            return super().wrap_bio(incoming, outgoing, server_side, host, session=session)

    tls = OriginTLS(ssl.PROTOCOL_TLS_CLIENT)
    tls.load_default_certs()
    return httpx.AsyncClient(trust_env=False, proxy=proxy, verify=tls, timeout=timeout)


class SourceNotFound(RunnerError):
    """A real HTTP 404, distinct from a denied or failed transfer."""


async def _read_body(response: httpx.Response, limit: int = _MAX_BODY, *, sink=None, progress=None) -> bytes:
    # A blocked redirect or permanent failure must not spend the session's retry allowance.
    if response.is_redirect:
        raise RunnerError("Public source redirects are not permitted")
    if response.status_code == 404:
        raise SourceNotFound("Public source rejected the request")
    if response.is_client_error and response.status_code not in (408, 429):
        raise RunnerError("Public source rejected the request")
    if not response.is_success:
        raise RunnerError("Could not retrieve the public source")
    encoding = response.headers.get("content-encoding", "identity").lower()
    if encoding not in {"identity", "gzip"} or (sink and encoding != "identity"):
        raise RunnerError("Unsupported public response encoding")
    data = bytearray()
    received = 0
    async for chunk in response.aiter_raw():
        received += len(chunk)
        if progress:
            await progress(len(chunk))
        if received > limit:
            raise RunnerError(_SIZE_ERROR)
        if sink:
            sink.write(chunk)
        else:
            data.extend(chunk)
    if encoding == "gzip":
        with gzip.GzipFile(fileobj=BytesIO(data)) as decoded:
            result = decoded.read(limit + 1)
        if len(result) > limit:
            raise RunnerError(_SIZE_ERROR)
        return result
    return bytes(data)


async def fetch_public_bytes(
    url: str, *, limit: int, accept: str = "*/*", brave_key: str | None = None,
    timeout: float | None = None, redirects: int = 0, sink=None, progress=None, idle=None,
) -> bytes:
    timeout = _TIMEOUT if timeout is None else timeout
    if not is_public_documentation_url(url):
        raise RunnerError("Expected a public HTTPS URL without credentials")
    target = httpx.URL(url)
    host = target.raw_host.decode()
    headers = {"Accept": accept, "Host": target.netloc.decode(), "User-Agent": "ReproAgent/0.1",
               "Accept-Encoding": "identity" if sink else "gzip, identity"}
    if brave_key:
        if not url.startswith(_BRAVE_ENDPOINT + "?"):
            raise RunnerError("Invalid Brave destination")
        headers["X-Subscription-Token"] = brave_key
    try:
        async with active_timeout(timeout):
            address = await _resolve(host, target.port or 443)
            # Pin the connection, retaining the original HTTP authority and TLS name.
            # No environment proxy, shared cookie jar or second hostname lookup.
            async with public_client(host, idle or timeout) as client:
                async with client.stream(
                    "GET", target.copy_with(host=address),
                    headers=headers,
                    extensions={"sni_hostname": host},
                ) as response:
                    if (redirects and not brave_key and response.status_code in (301, 302, 303, 307, 308)
                            and (location := response.headers.get("location"))):
                        # Revalidate the absolute destination and pin its own DNS result. No header reuse.
                        return await fetch_public_bytes(urljoin(url, location), limit=limit, accept=accept,
                                                        timeout=timeout, redirects=redirects - 1,
                                                        sink=sink, progress=progress, idle=idle)
                    return await _read_body(response, limit, sink=sink, progress=progress)
    except httpx.TimeoutException as exc:
        raise TimeoutError("Upstream connection or read timed out") from exc
    except (httpx.HTTPError, httpx.InvalidURL, OSError, EOFError, zlib.error, ValueError):
        raise RunnerError("Could not retrieve the public source") from None


async def fetch_public_text(url: str, *, brave_key: str | None = None, page=False) -> str:
    # Large release histories often exceed the public page limit.
    package = re.fullmatch(r"https://pypi\.org/pypi/[\w.-]+/json", url)
    data = await fetch_public_bytes(url, limit=8 * 1024**2 if package else _MAX_BODY, brave_key=brave_key,
                                    redirects=5 if page and not brave_key else 0)
    return data.decode("utf-8", errors="replace")


class _PageText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.article: list[str] = []
        self._content = 0
        self._pre = False
        self._ignored: list[str] = []

    def _append(self, text):
        if self._ignored:
            return
        self.parts.append(text)
        if self._content:
            self.article.append(text)

    def handle_starttag(self, tag, attrs):
        if tag in {"head", "script", "style", "nav", "noscript", "footer", "template"}:
            self._ignored.append(tag)
        elif tag in {"article", "main"}:
            self._content += 1
        elif not self._ignored:
            if tag == "pre":
                self._pre = True
                self._append("\n```\n")
            elif tag == "code" and not self._pre:
                self._append("`")
            elif tag == "li":
                self._append("\n- ")
            elif re.fullmatch("h[1-6]", tag):
                self._append("\n" + "#" * int(tag[1]) + " ")
            elif tag in {"br", "p", "div"}:
                self._append("\n")

    def handle_endtag(self, tag):
        if self._ignored and tag == self._ignored[-1]:
            self._ignored.pop()
        elif tag in {"article", "main"} and self._content:
            self._content -= 1
        elif tag == "pre" and self._pre:
            self._append("\n```\n")
            self._pre = False
        elif tag == "code" and not self._pre:
            self._append("`")
        elif tag in {"p", "li", "div", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self._append("\n")

    def handle_data(self, data):
        if self._pre:
            self._append(data)
        elif data.strip():
            self._append(re.sub(r"\s+", " ", data))

    def excerpt(self, offset: int = 0, length: int = 6000, search_term: str | None = None) -> str:
        text = "".join(self.article or self.parts).strip()
        if search_term:
            match = re.compile(re.escape(search_term.strip()), re.I).search(text, offset)
            if not match:
                return ""
            offset = match.start()
        return text[offset:offset + length]


_BRAVE_ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
_DEFAULT = ("github", "stackoverflow")
_PACKAGE = re.compile(r"[a-z0-9](?:[a-z0-9._-]{0,198}[a-z0-9])?", re.I | re.ASCII)


def providers(query: str, sources=None) -> tuple[str, ...]:
    selected = tuple(dict.fromkeys(sources or _DEFAULT))
    if "pypi" in selected and not _PACKAGE.fullmatch(query):
        selected = tuple(item for item in selected if item != "pypi")
    if "brave" in selected and not getenv("REPROAGENT_BRAVE_API_KEY", "").strip():
        selected = tuple(item for item in selected if item != "brave")
    return selected


class CommunityResearch:
    def __init__(self, *, supplied_urls: tuple[str, ...] = ()):
        self.supplied_urls = supplied_urls

    async def search(self, query: str, *, limit: int, sources: tuple[str, ...] | None = None) -> list[dict[str, str]]:
        if not is_public_query(query):
            raise RunnerError("Expected public keywords without secrets or local paths")
        selected = providers(query, sources)
        methods = {"github": self._github, "stackoverflow": self._stack_exchange,
                   "pypi": self._pypi, "brave": self._brave}
        if not selected or not set(selected) <= methods.keys():
            return [{"warning": "source_unavailable_or_invalid_package"}]
        responses = await asyncio.gather(*(methods[key](query, limit) for key in selected), return_exceptions=True)
        if all(isinstance(response, RunnerError) for response in responses):
            if sources:
                return [{"warning": "sources_unavailable"}]
            raise RunnerError("All configured community searches failed")
        for response in responses:
            if isinstance(response, BaseException) and not isinstance(response, RunnerError):
                raise response
        available = [response for response in responses if isinstance(response, list)]
        unique = {}
        for row in zip_longest(*available):
            for item in row:
                if item is not None:
                    unique.setdefault(item["url"], item)
        results = list(unique.values())[:limit]
        if len(available) < len(responses):
            results.append({"warning": "partial_community_failure"})
        return results

    async def fetch(
        self, url: str, *, offset: int = 0, length: int = 6000, search_term: str | None = None,
    ) -> dict[str, str]:
        if not 0 <= offset <= _MAX_BODY or not 1 <= length <= 6000 or (
            search_term is not None and not 1 <= len(search_term.strip()) <= 128
        ):
            raise RunnerError("Invalid public page slice")
        page = _PageText()
        # A discussion supplied by the user may identify one comment. Keep its Markdown
        # links and exact reply scope instead of flattening the entire HTML page.
        from .importer import PublicDiscussionImporter, UnsupportedSource, uses_legacy_import_api
        if url in self.supplied_urls and uses_legacy_import_api(url):
            try:
                _, body = await PublicDiscussionImporter().load(url)
            except UnsupportedSource as exc:
                raise RunnerError("Could not identify the supplied discussion or reply.") from exc
            page.parts.append(body)
        else:
            page.feed(await fetch_public_text(url, page=True))
            page.close()
        return {"url": url, "excerpt": page.excerpt(offset, length, search_term)}

    async def _pypi(self, query: str, limit: int) -> list[dict[str, str]]:
        url = f"https://pypi.org/pypi/{query}/json"
        try:
            payload = json.loads(await fetch_public_text(url))
            info = payload["info"]
            metadata = {key: info.get(key) for key in ("name", "version", "requires_python", "requires_dist", "summary")}
            metadata["versions"] = list(payload.get("releases", {}))[-60:]
            return [{"url": url, "excerpt": json.dumps(metadata, ensure_ascii=False)[:4000]}]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise RunnerError("Invalid package metadata") from None

    async def _brave(self, query: str, limit: int) -> list[dict[str, str]]:
        params = urlencode({"q": query, "count": limit})
        try:
            raw = await fetch_public_text(_BRAVE_ENDPOINT + "?" + params, brave_key=getenv("REPROAGENT_BRAVE_API_KEY"))
            return [{"url": item["url"], "excerpt": str(item.get("description") or item["title"])[:4000]}
                    for item in json.loads(raw)["web"]["results"] if is_public_documentation_url(item.get("url"))]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise RunnerError("Invalid web search response") from None

    async def _github(self, query: str, limit: int) -> list[dict[str, str]]:
        params = urlencode({"q": query + " is:issue", "per_page": limit})
        return await self._search_api(
            "https://api.github.com/search/issues?" + params, "html_url", "body",
        )

    async def _stack_exchange(self, query: str, limit: int) -> list[dict[str, str]]:
        params = urlencode({
            "q": query, "site": "stackoverflow", "pagesize": limit, "filter": "withbody",
        })
        return await self._search_api(
            "https://api.stackexchange.com/2.3/search/advanced?" + params, "link", "body",
        )

    async def _search_api(self, url: str, link_field: str, body_field: str) -> list[dict[str, str]]:
        try:
            items = json.loads(await fetch_public_text(url))["items"]
            return [
                {"url": item[link_field], "excerpt": (item.get(body_field) or item["title"])[:4_000]}
                for item in items if item.get(link_field) and item.get("title")
            ]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise RunnerError("Invalid community search response") from None
