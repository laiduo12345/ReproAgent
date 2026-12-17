import asyncio
import gzip
import json
import re
from itertools import zip_longest
from html.parser import HTMLParser
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from reproagent.domain.ports import RunnerError

_DOC_HOSTS = frozenset({"docs.python.org", "pandas.pydata.org", "numpy.org", "docs.opencv.org"})
_MAX_BODY = 512_000


_GBK_QUERY = "Python GBK UnicodeDecodeError open encoding CSV"
_ABI_QUERY = "NumPy OpenCV cv2 multiarray ImportError ABI"
_UNICODE_DOC = "https://docs.python.org/3.11/howto/unicode.html#reading-and-writing-unicode-data"
_NUMPY_ABI_DOC = "https://numpy.org/doc/stable/user/troubleshooting-importerror.html#downstream-importerror-attributeerror-or-c-api-abi-incompatibility"
_COMMUNITY_TOPICS = {
    _GBK_QUERY: (r"\b(?:gbk|cp936|gb18030)\b", r"\b(?:decode|decoding|unicodedecodeerror|encoding)\b"),
    _ABI_QUERY: (r"\bnumpy\b", r"\b(?:opencv|cv2)\b", r"\b(?:abi|importerror|multiarray|_array_api)\b"),
}


def focused_failure_query(topic: str, environment: tuple[str, ...]) -> str | None:
    public_terms = " ".join((topic, *environment))
    if re.search(r"\b(?:gbk|cp936|gb18030)\b", public_terms, re.I | re.ASCII) and re.search(
        r"\b(?:csv|unicodedecodeerror)\b|解码|乱码", topic, re.I | re.ASCII,
    ):
        return _GBK_QUERY
    if re.search(r"\bnumpy\b", public_terms, re.I | re.ASCII) and re.search(
        r"\b(?:opencv|cv2)\b", public_terms, re.I | re.ASCII,
    ) and re.search(r"\b(?:abi|importerror|multiarray|_array_api)\b|导入失败|无法导入", topic, re.I | re.ASCII):
        return _ABI_QUERY
    return None


def is_public_documentation_url(value: object) -> bool:
    if not isinstance(value, str) or any(ord(char) < 32 for char in value):
        return False
    try:
        target = urlsplit(value)
        return target.scheme == "https" and target.netloc in _DOC_HOSTS
    except ValueError:
        return False


def documentation_for(query: str, environment: tuple[str, ...]) -> tuple[str, ...]:
    """Resolve known library topics to official reference pages before examining community links."""
    focused = focused_failure_query(query, environment)
    if focused is not None:
        return (_UNICODE_DOC if focused == _GBK_QUERY else _NUMPY_ABI_DOC,)
    # ASCII token boundaries also match library names adjacent to Chinese prose.
    if not re.search(r"\bpandas\b", " ".join((query, *environment)), re.I | re.ASCII):
        return ()
    if not re.search(r"\b(?:read_csv|csv|int64|nullable\s+integers?)\b|可空整数", query, re.I | re.ASCII):
        return ()
    # A range, a pre-release or a neighbouring package is not a confirmed pandas release.
    versions = {
        match[1] for fact in environment
        for match in re.finditer(
            r"\bpandas\b\s*(?:version|版本)?\s*(?:==?|[:：])?\s*v?(\d+\.\d+(?:\.\d+)?)(?=$|[\s,;，；)])",
            fact, re.I | re.ASCII,
        )
    }
    version = versions.pop() if len(versions) == 1 else None
    root = (f"https://pandas.pydata.org/pandas-docs/version/{version}"
            if version else "https://pandas.pydata.org/docs")
    return (f"{root}/reference/api/pandas.read_csv.html", f"{root}/user_guide/integer_na.html")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _PageText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.article: list[str] = []
        self._inside_article = False
        self._ignored: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag in {"head", "script", "style", "nav"} and self._ignored is None:
            self._ignored = tag
        if tag == "article":
            self._inside_article = True

    def handle_endtag(self, tag):
        if tag == self._ignored:
            self._ignored = None
        if tag == "article":
            self._inside_article = False

    def handle_data(self, data):
        if self._ignored is None and (text := " ".join(data.split())):
            self.parts.append(text)
            if self._inside_article:
                self.article.append(text)

    def excerpt(self, url: str) -> str:
        text = " ".join(self.article or self.parts)
        if url == _UNICODE_DOC:
            section = re.search(r"Once you.ve written some code that works with Unicode data", text, re.I)
            if section:
                return text[section.start():section.start() + 2_400]
        if url == _NUMPY_ABI_DOC:
            section = re.search(r"If you see a message such as", text, re.I)
            if section:
                return text[section.start():section.start() + 2_400]
        if urlsplit(url).path.endswith("/pandas.read_csv.html"):
            parameter = re.search(r"\bdtype\s+(?:dtype|Type name|str|dict|Data type)", text, re.I)
            if parameter:
                return text[parameter.start():parameter.start() + 1_600]
        return text[:4_000]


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
        topics = _COMMUNITY_TOPICS.get(query, ())
        results = [
            item for item in unique.values()
            if all(re.search(term, item["excerpt"], re.I | re.ASCII) for term in topics)
        ][:limit]
        if len(sources) < len(responses):
            results.append({"warning": "partial_community_failure"})
        return results

    async def fetch(self, url: str) -> dict[str, str]:
        if not is_public_documentation_url(url):
            raise RunnerError("Documentation URL is outside the public documentation allowlist")
        content = await asyncio.to_thread(fetch_public_text, url)
        page = _PageText()
        page.feed(content)
        return {"url": url, "excerpt": page.excerpt(url)}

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
                {"url": item[link_field], "excerpt": (item["title"] + "\n" + (item.get(body_field) or ""))[:4_000]}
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
