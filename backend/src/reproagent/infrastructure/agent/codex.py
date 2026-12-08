import asyncio
import json
from collections.abc import Awaitable, Callable
from itertools import count
from typing import Literal

from .adapters import AgentBackendError, AgentTurn, JSON

ApprovalDecision = Literal["accept", "decline", "cancel"]
ApprovalHandler = Callable[[str, JSON], Awaitable[ApprovalDecision]]
ItemHandler = Callable[[str, JSON], None]

_APPROVAL_METHODS = {
    "item/commandExecution/requestApproval",
    "item/fileChange/requestApproval",
}


class CodexAppServerClient:
    """One ephemeral, read-only Codex thread per invocation over stdio."""

    def __init__(
        self,
        *,
        executable: str = "codex",
        model: str | None = None,
        cwd: str | None = None,
        timeout: float = 120,
        on_item: ItemHandler | None = None,
        on_approval: ApprovalHandler | None = None,
    ) -> None:
        self._executable = executable
        self._model = model
        self._cwd = cwd
        self._timeout = timeout
        self._on_item = on_item
        self._on_approval = on_approval

    async def run(self, prompt: str) -> AgentTurn:
        try:
            process = await asyncio.create_subprocess_exec(
                self._executable, "app-server", "--listen", "stdio://",
                "-c", "shell_environment_policy.inherit=none",
                cwd=self._cwd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=4 * 1024 * 1024,
            )
        except OSError as exc:
            raise AgentBackendError("Could not launch Codex App Server") from exc

        try:
            async with asyncio.timeout(self._timeout):
                connection = _Connection(process.stdin, process.stdout, self._on_approval)
                return await self._run_turn(connection, prompt)
        except TimeoutError:
            raise AgentBackendError("Codex App Server turn timed out") from None
        except (BrokenPipeError, ConnectionResetError):
            raise AgentBackendError("Codex App Server closed its input") from None
        except (KeyError, TypeError, AttributeError):
            raise AgentBackendError("Malformed Codex App Server response") from None
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()

    async def _run_turn(self, connection: "_Connection", prompt: str) -> AgentTurn:
        await connection.request("initialize", {
            "clientInfo": {"name": "reproagent", "version": "0.1.0"},
        })
        await connection.send({"method": "initialized"})
        settings: JSON = {
            "ephemeral": True,
            "sandbox": "read-only",
            "approvalPolicy": "on-request" if self._on_approval else "never",
        }
        if self._model:
            settings["model"] = self._model
        thread = await connection.request("thread/start", settings)
        connection.thread_id = thread["thread"]["id"]

        notifications: list[JSON] = []
        turn = await connection.request("turn/start", {
            "threadId": connection.thread_id,
            "input": [{"type": "text", "text": prompt}],
        }, notifications)
        connection.turn_id = turn["turn"]["id"]

        messages: list[str] = []
        final_messages: list[str] = []
        for event in notifications:
            result = self._handle_event(connection, event, messages, final_messages)
            if result is not None:
                return result
        while True:
            event = await connection.receive()
            result = self._handle_event(connection, event, messages, final_messages)
            if result is not None:
                return result

    def _handle_event(
        self, connection: "_Connection", message: JSON, messages: list[str], final_messages: list[str]
    ) -> AgentTurn | None:
        method = message.get("method", "")
        params = message.get("params", {})
        if params.get("threadId") != connection.thread_id:
            return None
        if method == "turn/completed" and params["turn"]["id"] == connection.turn_id:
            status = params["turn"]["status"]
            if status != "completed":
                raise AgentBackendError(f"Codex turn ended with status {status}")
            return AgentTurn("\n".join(final_messages or messages))
        if method.startswith("item/") and params.get("turnId") == connection.turn_id:
            if self._on_item:
                self._on_item(method, params)
            if method == "item/completed" and params["item"]["type"] == "agentMessage":
                item = params["item"]
                phase = item.get("phase")
                if phase == "final_answer":
                    final_messages.append(item["text"])
                elif phase != "commentary":
                    messages.append(item["text"])
        return None


class _Connection:
    def __init__(
        self, writer: asyncio.StreamWriter, reader: asyncio.StreamReader,
        on_approval: ApprovalHandler | None,
    ) -> None:
        self._writer = writer
        self._reader = reader
        self._on_approval = on_approval
        self._ids = count(1)
        self.thread_id: str | None = None
        self.turn_id: str | None = None

    async def send(self, message: JSON) -> None:
        self._writer.write(json.dumps(message).encode() + b"\n")
        await self._writer.drain()

    async def receive(self) -> JSON:
        while True:
            try:
                line = await self._reader.readline()
                if not line:
                    raise AgentBackendError("Codex App Server exited before completing the turn")
                message = json.loads(line)
            except ValueError:
                raise AgentBackendError("Invalid Codex App Server JSONL message") from None
            if not isinstance(message, dict):
                raise AgentBackendError("Invalid Codex App Server JSONL message")
            if "method" not in message or "id" not in message:
                return message
            await self._answer_server_request(message)

    async def request(
        self, method: str, params: JSON, notifications: list[JSON] | None = None
    ) -> JSON:
        request_id = next(self._ids)
        await self.send({"id": request_id, "method": method, "params": params})
        while True:
            message = await self.receive()
            if message.get("id") == request_id:
                if "error" in message:
                    code = message["error"].get("code")
                    raise AgentBackendError(f"Codex rejected {method} (RPC code {code})")
                return message["result"]
            if notifications is not None and "method" in message:
                notifications.append(message)

    async def _answer_server_request(self, message: JSON) -> None:
        method = message["method"]
        reply: JSON = {"id": message["id"]}
        if method in _APPROVAL_METHODS:
            params = message["params"]
            decision: ApprovalDecision = "decline"
            if (
                self._on_approval is not None and self.turn_id is not None
                and params.get("threadId") == self.thread_id
                and params.get("turnId") == self.turn_id
            ):
                decision = await self._on_approval(method, params)
            if decision not in {"accept", "decline", "cancel"}:
                decision = "decline"
            reply["result"] = {"decision": decision}
        else:
            reply["error"] = {"code": -32601, "message": "Unsupported server request"}
        await self.send(reply)
