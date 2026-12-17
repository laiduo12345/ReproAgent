import asyncio
import json
import shutil
import sys
from collections.abc import Awaitable, Callable
from contextlib import suppress
from itertools import count
from os import environ
from pathlib import Path
from platform import machine
from tempfile import TemporaryDirectory
from typing import Literal

from .adapters import (
    AgentBackendError, AgentTurn, JSON, TransientModelError, model_stream, reported_token_count, transient_http_status,
)
from .codex_approval import ProposalCapture

ApprovalDecision = Literal["accept", "decline", "cancel"]
ApprovalHandler = Callable[[str, JSON], Awaitable[ApprovalDecision]]
ItemHandler = Callable[[str, JSON], None]

_APPROVAL_METHODS = {
    "item/commandExecution/requestApproval",
    "item/fileChange/requestApproval",
}


_SHUTDOWN_GRACE_SECONDS = 2


def _windows_codex_executable(executable: str) -> str:
    launcher = shutil.which(executable)
    if launcher:
        path = Path(launcher).absolute()
        if path.suffix.lower() == ".exe":
            return str(path)
        if path.stem.lower() == "codex" and path.suffix.lower() in {"", ".cmd", ".ps1"}:
            modules = path.parent.parent if path.parent.name.lower() == ".bin" else path.parent / "node_modules"
            package = modules / "@openai" / "codex"
            # npm may install the native package inside Codex or hoist it into node_modules.
            architectures = ("arm64", "x64") if machine().lower() in {"arm64", "aarch64"} else ("x64",)
            for arch in architectures:
                prefix = "aarch64" if arch == "arm64" else "x86_64"
                target = f"{prefix}-pc-windows-msvc"
                native_package = Path("@openai") / f"codex-win32-{arch}"
                for root in (package / "node_modules" / native_package, modules / native_package, package):
                    candidate = root / "vendor" / target / "bin" / "codex.exe"
                    if candidate.is_file():
                        return str(candidate)

    if executable == "codex":
        native = shutil.which("codex.exe")
        if native:
            return str(Path(native).absolute())
    raise CodexLaunchError("Could not find a native Codex executable on Windows; pass the path to codex.exe")


def _transient_error(info) -> bool:
    if isinstance(info, str):
        return info in {"serverOverloaded", "internalServerError", "responseStreamDisconnected",
                        "responseStreamConnectionFailed", "responseTooManyFailedAttempts"}
    if isinstance(info, dict):
        for name in ("responseStreamDisconnected", "responseStreamConnectionFailed",
                     "responseTooManyFailedAttempts", "httpConnectionFailed"):
            details = info.get(name)
            if isinstance(details, dict):
                status = details.get("httpStatusCode")
                return status is None or transient_http_status(status)
    return False


class CodexLaunchError(AgentBackendError):
    pass


class CodexTimeout(TransientModelError):
    pass


class LoginRequired(AgentBackendError):
    pass


class CodexAppServerClient:
    """One ephemeral, read-only Codex thread per invocation over stdio."""

    def __init__(
        self,
        *,
        executable: str = "codex",
        model: str | None = None,
        cwd: str | None = None,
        timeout: float = 120,
        check_login: bool = False,
        on_item: ItemHandler | None = None,
        on_approval: ApprovalHandler | None = None,
        sandbox_proposals: bool = False,
    ) -> None:
        self._executable = executable
        self._model = model
        self._cwd = cwd
        self._timeout = timeout
        self._check_login = check_login
        self._on_item = on_item
        self._on_approval = on_approval
        self._sandbox_proposals = sandbox_proposals

    async def run(self, prompt: str) -> AgentTurn:
        if self._sandbox_proposals:
            with TemporaryDirectory(prefix="reproagent-codex-") as root:
                return await self._invoke(prompt, ProposalCapture(Path(root).resolve()))
        return await self._invoke(prompt, None)

    async def _invoke(self, prompt: str, capture: ProposalCapture | None) -> AgentTurn:
        executable = self._executable
        if sys.platform == "win32":
            executable = _windows_codex_executable(executable)
        try:
            process = await asyncio.create_subprocess_exec(
                executable, "app-server", "--listen", "stdio://",
                "-c", "shell_environment_policy.inherit=none",
                cwd=capture.root if capture else self._cwd,
                env={name: value for name, value in environ.items() if name.upper() not in {
                    "REPROAGENT_MODEL_API_KEY", "REPROAGENT_RESEARCH_MODEL_API_KEY",
                    "REPROAGENT_EXECUTION_MODEL_API_KEY",
                }},
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=4 * 1024 * 1024,
            )
        except OSError as exc:
            raise CodexLaunchError("Could not launch Codex App Server") from exc

        connection = _Connection(process.stdin, process.stdout, self._on_approval, capture)
        try:
            async with asyncio.timeout(self._timeout):
                return await self._run_turn(connection, prompt)
        except asyncio.CancelledError as error:
            # Keep the original cancellation for asyncio.timeout and lease-loss handling.
            if connection.turn_id and model_stream.get():
                with suppress(OSError, TimeoutError):
                    async with asyncio.timeout(0.5):
                        await connection.send({"id": "stop", "method": "turn/interrupt", "params": {
                            "threadId": connection.thread_id, "turnId": connection.turn_id,
                        }})
            error.codex_total_tokens = connection.total_tokens
            raise
        except AgentBackendError as error:
            if error.total_tokens is None and connection.total_tokens is not None:
                error.total_tokens = connection.total_tokens
                error.partial_usage = True
            raise
        except TimeoutError:
            raise CodexTimeout("Codex App Server turn timed out", total_tokens=connection.total_tokens,
                               partial_usage=True) from None
        except (BrokenPipeError, ConnectionResetError):
            raise TransientModelError("Codex App Server closed its input", total_tokens=connection.total_tokens,
                                    partial_usage=True) from None
        except (KeyError, TypeError, AttributeError):
            raise AgentBackendError("Malformed Codex App Server response", total_tokens=connection.total_tokens,
                                    partial_usage=True) from None
        finally:
            process.stdin.close()
            try:
                await asyncio.wait_for(process.communicate(), timeout=_SHUTDOWN_GRACE_SECONDS)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.communicate()

    async def _run_turn(self, connection: "_Connection", prompt: str) -> AgentTurn:
        await connection.request("initialize", {
            "clientInfo": {"name": "reproagent", "version": "0.1.0"},
        })
        await connection.send({"method": "initialized"})
        if self._check_login:
            account = await connection.request("account/read", {"refreshToken": False})
            if account.get("requiresOpenaiAuth") and not account.get("account"):
                raise LoginRequired("Codex CLI login required")
        settings: JSON = {
            "ephemeral": True,
            "sandbox": "read-only",
            "approvalPolicy": "on-request" if self._on_approval or connection.capture else "never",
        }
        if connection.capture:
            settings.update(approvalsReviewer="user", cwd=str(connection.capture.root))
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
        if method == "thread/tokenUsage/updated" and params.get("turnId") == connection.turn_id:
            # Each call creates an ephemeral thread with exactly one turn. Cumulative
            # totals also include earlier provider requests within that same turn.
            usage = params.get("tokenUsage")
            total = usage.get("total") if isinstance(usage, dict) else None
            if isinstance(total, dict):
                count = reported_token_count(total.get("totalTokens"))
                if count is not None:
                    connection.total_tokens = count
            return None
        if method == "turn/completed" and params["turn"]["id"] == connection.turn_id:
            status = params["turn"]["status"]
            if connection.capture and connection.capture.requested:
                if status == "interrupted" and connection.capture.proposal:
                    return AgentTurn(None, total_tokens=connection.total_tokens, proposal=connection.capture.proposal)
                raise AgentBackendError("Unsupported Codex approval request", total_tokens=connection.total_tokens)
            if status != "completed":
                error = params["turn"].get("error")
                info = error.get("codexErrorInfo") if isinstance(error, dict) else None
                if info == "unauthorized":
                    raise LoginRequired("Codex CLI login required", total_tokens=connection.total_tokens)
                if status == "failed" and _transient_error(info):
                    raise TransientModelError("Codex stream unavailable", total_tokens=connection.total_tokens)
                raise AgentBackendError(f"Codex turn ended with status {status}", total_tokens=connection.total_tokens)
            return AgentTurn("\n".join(final_messages or messages), total_tokens=connection.total_tokens)
        if method.startswith("item/") and params.get("turnId") == connection.turn_id:
            if connection.capture and method in ("item/started", "item/completed"):
                connection.capture.observe(method, params["item"])
            if emit := model_stream.get():
                connection.stream_item(method, params, emit)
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
        on_approval: ApprovalHandler | None, capture: ProposalCapture | None = None,
    ) -> None:
        self._writer = writer
        self._reader = reader
        self.capture = capture
        self._on_approval = capture.intercept if capture else on_approval
        self._ids = count(1)
        self.thread_id: str | None = None
        self.turn_id: str | None = None
        self.total_tokens: int | None = None
        self.commentary: set[str] = set()
        self.streamed: set[str] = set()

    def stream_item(self, method: str, params: JSON, emit) -> None:
        item = params.get("item") or {}
        item_id = params.get("itemId") or item.get("id")
        if item.get("type") == "agentMessage":
            if item.get("phase") == "commentary":
                self.commentary.add(item_id)
            elif item.get("phase") == "final_answer":
                self.commentary.discard(item_id)
        delta = params.get("delta")
        if method == "item/reasoning/summaryTextDelta" and isinstance(delta, str):
            emit("reasoning", delta)
        elif method == "item/agentMessage/delta" and isinstance(delta, str):
            self.streamed.add(item_id)
            emit("reasoning" if item_id in self.commentary else "content", delta)
        elif method == "item/completed" and item.get("type") == "agentMessage" and item_id not in self.streamed:
            emit("reasoning" if item_id in self.commentary else "content", item["text"])

    async def send(self, message: JSON) -> None:
        self._writer.write(json.dumps(message).encode() + b"\n")
        await self._writer.drain()

    async def receive(self) -> JSON:
        while True:
            try:
                line = await self._reader.readline()
                if not line:
                    raise TransientModelError("Codex App Server exited before completing the turn")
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
            decision: ApprovalDecision = "cancel" if self.capture else "decline"
            if (
                self._on_approval is not None and self.turn_id is not None
                and params.get("threadId") == self.thread_id
                and params.get("turnId") == self.turn_id
            ):
                decision = await self._on_approval(method, params)
            if decision not in {"accept", "decline", "cancel"}:
                decision = "decline"
            available = params.get("availableDecisions")
            if isinstance(available, list) and decision not in available:
                if self.capture:
                    self.capture.proposal = None
                if "cancel" in available:
                    decision = "cancel"
                elif "decline" in available:
                    decision = "decline"
                else:
                    raise AgentBackendError("No safe Codex approval response", total_tokens=self.total_tokens)
            reply["result"] = {"decision": decision}
        else:
            reply["error"] = {"code": -32601, "message": "Unsupported server request"}
        await self.send(reply)
