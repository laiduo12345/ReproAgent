import asyncio
import gzip
import json
from itertools import zip_longest
from html.parser import HTMLParser
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from reproagent.domain.ports import RunnerError

_DOC_HOSTS = frozenset({"docs.python.org", "pandas.pydata.org", "numpy.org", "docs.opencv.org"})
_MAX_BODY = 512_000


def is_public_documentation_url(value: object) -> bool:
    if not isinstance(value, str) or any(ord(char) < 32 for char in value):
        return False
    try:
        target = urlsplit(value)
        return target.scheme == "https" and target.netloc in _DOC_HOSTS
    except ValueError:
        return False


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _PageText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._ignored: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag in {"head", "script", "style"} and self._ignored is None:
            self._ignored = tag

    def handle_endtag(self, tag):
        if tag == self._ignored:
            self._ignored = None

    def handle_data(self, data):
        if self._ignored is None and data.strip():
            self.parts.append(data.strip())


class CommunityResearch:
    async def search(self, query: str, *, limit: int) -> list[dict[str, str]]:
        responses = await asyncio.gather(
            asyncio.to_thread(self._github, query, limit),
            asyncio.to_thread(self._stack_exchange, query, limit),
            return_exceptions=True,
        )
        if all(isinstance(response, RunnerError) for response in responses):
            raise RunnerError("All configured community searches failed")
        for response in responses:
            if isinstance(response, BaseException) and not isinstance(response, RunnerError):
                raise response
        sources = [response for response in responses if isinstance(response, list)]
        unique = {}
        for row in zip_longest(*sources):
            for item in row:
                if item is not None:
                    unique.setdefault(item["url"], item)
        results = list(unique.values())[:limit]
        if len(sources) < len(responses):
            results.append({"warning": "partial_community_failure"})
        return results

    async def fetch(self, url: str) -> dict[str, str]:
        if not is_public_documentation_url(url):
            raise RunnerError("Documentation URL is outside the public documentation allowlist")
        content = await asyncio.to_thread(fetch_public_text, url)
        page = _PageText()
        page.feed(content)
        return {"url": url, "excerpt": " ".join(page.parts)[:4_000]}

    def _github(self, query: str, limit: int) -> list[dict[str, str]]:
        params = urlencode({"q": query + " is:issue", "per_page": limit})
        return self._search_api(
            "https://api.github.com/search/issues?" + params, "html_url", "body",
        )

    def _stack_exchange(self, query: str, limit: int) -> list[dict[str, str]]:
        params = urlencode({
            "q": query, "site": "stackoverflow", "pagesize": limit, "filter": "withbody",
        })
        return self._search_api(
            "https://api.stackexchange.com/2.3/search/advanced?" + params, "link", "body",
        )

    def _search_api(self, url: str, link_field: str, body_field: str) -> list[dict[str, str]]:
        try:
            items = json.loads(fetch_public_text(url))["items"]
            return [
                {"url": item[link_field], "excerpt": (item.get(body_field) or item["title"])[:4_000]}
                for item in items if item.get(link_field) and item.get("title")
            ]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise RunnerError("Invalid community search response") from None


def fetch_public_text(url: str) -> str:
    request = Request(url, headers={"User-Agent": "ReproAgent/0.1"})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=12) as response:
            if response.headers.get("Content-Encoding") == "gzip":
                with gzip.GzipFile(fileobj=response) as decoded:
                    data = decoded.read(_MAX_BODY + 1)
            else:
                data = response.read(_MAX_BODY + 1)
    except (URLError, OSError):
        raise RunnerError("Could not retrieve the public source") from None
    if len(data) > _MAX_BODY:
        raise RunnerError("Public source exceeded the response size limit")
    return data.decode("utf-8", errors="replace")
