"""Import named public discussion resources through their platform APIs."""

import asyncio
import json
import re
from collections.abc import Callable
from html import unescape
from urllib.parse import urlsplit

from reproagent.domain.models import ImportedSource
from reproagent.domain.ports import RunnerError

from .public import fetch_public_text

_ISSUE = re.compile(r"/([\w.-]+)/([\w.-]+)/issues/([1-9][0-9]*)/?", re.ASCII)
_COMMENT = re.compile(r"issuecomment-([1-9][0-9]*)")
_QUESTION = re.compile(r"/questions/([1-9][0-9]*)(?:/[^/]+)?(?:/([1-9][0-9]*))?/?")
_QUESTION_SHORT = re.compile(r"/q/([1-9][0-9]*)(?:/[0-9]+)?/?")
_ANSWER = re.compile(r"/a/([1-9][0-9]*)(?:/[0-9]+)?/?")
_STACK_API = "https://api.stackexchange.com/2.3"
_STACK_QUERY = "?site=stackoverflow&filter=withbody"


class UnsupportedSource(ValueError):
    pass


class PublicDiscussionImporter:
    def __init__(self, fetch: Callable[[str], str] = fetch_public_text) -> None:
        self._fetch = fetch

    async def load(self, url: str) -> tuple[ImportedSource, str]:
        return await asyncio.to_thread(self._load, url)

    def _load(self, url: str) -> tuple[ImportedSource, str]:
        try:
            target = urlsplit(url)
        except ValueError as error:
            raise UnsupportedSource("Invalid discussion URL.") from error
        if target.scheme != "https":
            raise UnsupportedSource("Use an HTTPS link to a public discussion.")

        endpoint = None
        if target.netloc == "github.com" and (issue := _ISSUE.fullmatch(target.path)):
            owner, repo, number = issue.groups()
            if owner in {".", ".."} or repo in {".", ".."}:
                raise UnsupportedSource("Invalid repository name.")
            base = f"https://api.github.com/repos/{owner}/{repo}/issues"
            comment = _COMMENT.fullmatch(target.fragment)
            if target.fragment and comment is None:
                raise UnsupportedSource("Use an Issue or a link to one of its comments.")
            parent = f"{base}/{number}"
            endpoint = f"{base}/comments/{comment[1]}" if comment else parent
            item = self._json(endpoint)
            if "pull_request" in item or (comment and str(item.get("issue_url", "")).casefold() != parent.casefold()):
                raise UnsupportedSource("The selected content does not belong to the linked GitHub Issue.")
            body = item.get("body")
            source = ImportedSource(
                url=url, platform="github", kind="comment" if comment else "issue",
                title=_text(item, "title"), author=_text(item.get("user"), "login"),
            )
        elif target.netloc == "stackoverflow.com":
            question = _QUESTION.fullmatch(target.path) or _QUESTION_SHORT.fullmatch(target.path)
            answer = _ANSWER.fullmatch(target.path)
            question_id = question[1] if question else None
            answer_id = answer[1] if answer else question[2] if question and question.lastindex == 2 else None
            if question and re.fullmatch(r"(?:answer-)?[1-9][0-9]*", target.fragment):
                fragment_id = target.fragment.removeprefix("answer-")
                if answer_id is not None and answer_id != fragment_id:
                    raise UnsupportedSource("The link identifies two different answers.")
                answer_id = fragment_id
            elif target.fragment:
                raise UnsupportedSource("Use a question link or a link to a specific answer.")
            if answer_id:
                endpoint = f"{_STACK_API}/answers/{answer_id}{_STACK_QUERY}"
            elif question_id:
                endpoint = f"{_STACK_API}/questions/{question_id}{_STACK_QUERY}"
            if endpoint is None:
                raise UnsupportedSource("Use a Stack Overflow question or answer link.")
            payload = self._json(endpoint)
            items = payload.get("items")
            if not isinstance(items, list) or not items:
                raise RunnerError("The public discussion was not found.")
            item = items[0]
            if not isinstance(item, dict):
                raise RunnerError("Invalid response from Stack Overflow.")
            if question_id is not None and str(item.get("question_id")) != question_id:
                raise UnsupportedSource("The selected answer does not belong to the linked question.")
            body = item.get("body")
            title = _text(item, "title")
            author = _text(item.get("owner"), "display_name")
            source = ImportedSource(
                url=url, platform="stackoverflow", kind="answer" if answer_id else "question",
                title=unescape(title) if title else None, author=unescape(author) if author else None,
            )
        else:
            raise UnsupportedSource("Use a public GitHub Issue or Stack Overflow question or answer.")

        if not isinstance(body, str) or not body.strip():
            raise RunnerError("The selected discussion has no importable body.")
        return source, body

    def _json(self, endpoint: str) -> dict:
        try:
            result = json.loads(self._fetch(endpoint))
            if isinstance(result, dict):
                return result
        except (ValueError, UnicodeError):
            pass
        raise RunnerError("Invalid response from the discussion platform.")


def _text(data: object, key: str) -> str | None:
    value = data.get(key) if isinstance(data, dict) else None
    return value if isinstance(value, str) and value.strip() else None
