from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from fastmcp.exceptions import ToolError

from reproagent.domain.ports import ConversationMessage, RunnerError
from reproagent.infrastructure.agent.outbound import OutboundDenied, TaskSearch
from reproagent.infrastructure.search.public import CommunityResearch
from reproagent.infrastructure.search.clarification import QUOTE, attach_reader, supplied_links
from reproagent.infrastructure.search.importer import UnsupportedSource

URL = "https://docs.python.org/3/library/pathlib.html"
COMMENT = "https://github.com/org/repo/issues/3#issuecomment-123"


def message(text, **kwargs):
    return ConversationMessage(message_id="m", role="user", text=text, **kwargs)


class LinkTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.source, self.policy, self.importer, self.tools = AsyncMock(), Mock(), AsyncMock(), Mock()

    def register(self, url):
        attach_reader(self.tools, [message(url)], self.source, self.policy, "task", self.importer)
        return self.tools.tool.call_args.args[0]

    async def test_registering_does_not_fetch_or_reserve(self):
        self.register(URL)
        self.source.fetch.assert_not_awaited()
        self.importer.load.assert_not_awaited()
        self.policy.reserve.assert_not_called()

    async def test_selects_only_explicit_public_links(self):
        history = [message(URL, imported=True), message("> " + URL), message("```" + URL + "```"),
                   message("https://127.0.0.1/ https://user:pass@sample.org/ http://github.com/"),
                   message(COMMENT + QUOTE + URL)]
        self.assertEqual([COMMENT], supplied_links(history))
        reader = self.register(COMMENT)
        with self.assertRaises(ToolError):
            await reader(URL)
        self.policy.reserve.assert_not_called()

    async def test_specific_reply_cache_and_quota(self):
        reader = self.register(COMMENT)
        self.importer.load.return_value = (None, "the reply")
        self.assertEqual("the reply", (await reader(COMMENT))["untrusted_excerpt"])
        self.assertEqual("reply", (await reader(COMMENT, 4))["untrusted_excerpt"])
        self.policy.reserve.assert_called_once_with("task", 1, leave_for_model=True, import_url=COMMENT)
        self.importer.load.assert_awaited_once_with(COMMENT)
        self.source.fetch.assert_not_awaited()

    async def test_missing_reply_does_not_fall_back_to_whole_page(self):
        reader = self.register(COMMENT)
        self.importer.load.side_effect = UnsupportedSource("wrong issue")
        self.assertIn("warning", await reader(COMMENT))
        self.source.fetch.assert_not_awaited()

    async def test_confirmed_discussion_uses_metered_reply_and_preserves_attachment_links(self):
        task = TaskSearch(CommunityResearch(supplied_urls=(COMMENT,)), self.policy, "task")
        body = "Issue [input.pdf](https://github.com/user-attachments/files/22685841/input.pdf)"
        with patch("reproagent.infrastructure.search.importer.PublicDiscussionImporter.load",
                   new_callable=AsyncMock) as read:
            read.return_value = (None, body)
            page = await task.fetch(COMMENT, search_term="input.pdf")
            self.assertIn("https://github.com/user-attachments/", page["excerpt"])
            read.assert_awaited_once_with(COMMENT)
            self.policy.reserve.assert_called_once_with("task", 1, leave_for_model=True, public_page=True)
            read.side_effect = UnsupportedSource()
            with self.assertRaises(RunnerError):
                await task.fetch(COMMENT)

    async def test_public_page_and_denial(self):
        reader = self.register(URL)
        self.source.fetch.return_value = {"excerpt": "text"}
        self.assertEqual("text", (await reader(URL))["untrusted_excerpt"])
        self.policy.reserve.assert_called_once_with("task", 1, leave_for_model=True, public_page=True)
        self.policy.reserve.side_effect = OutboundDenied("offline")
        with self.assertRaises(OutboundDenied):
            await reader(URL, offset=1)
        self.source.fetch.assert_awaited_once()
