from reproagent.infrastructure.agent.adapters import AgentTurn


def json_text(reply: AgentTurn) -> str:
    text = (reply.text or "").strip()
    lines = text.splitlines()
    if len(lines) >= 3 and lines[0].casefold() in {"```json", "```"} and lines[-1] == "```":
        return "\n".join(lines[1:-1])
    return text


class LegacyJsonPreview:
    """Decode only the top-level reply string. Never expose JSON, partial escapes or retry output."""

    def __init__(self, emit):
        self.emit = emit
        self.raw = ""
        self.shown = ""
        self.repairing = False
        self.complete = False
        self.replace_text = False
        self.replace_reasoning = False

    def restart(self):
        # Keep partial output visible while waiting. Replace it on the first new
        # delta so that cancelling mid-backoff still saves the visible text.
        self.replace_reasoning = True
        if not self.repairing:
            self.raw = ""
            self.replace_text = True
            self.complete = False

    def __call__(self, kind: str, value: str):
        if kind == "reasoning":
            self.emit("replace_reasoning" if self.replace_reasoning else kind, value)
            self.replace_reasoning = False
            return
        if self.repairing or self.complete:
            return
        self.raw += value
        import re
        from pydantic_core import from_json
        # Pydantic's partial parser handles split escapes and unfinished JSON strings.
        try:
            raw = re.sub(r"^\s*```(?:json)?\s*", "", self.raw, flags=re.I)
            data = from_json(raw, allow_partial="trailing-strings")
            # Once the closing quote arrives the parser without trailing strings sees
            # the same field. Skip all later fact deltas, which may be much larger.
            if '"' in value and isinstance(data, dict) and "reply" in data:
                self.complete = "reply" in from_json(raw, allow_partial=True)
        except ValueError:
            return
        reply = data.get("reply") if isinstance(data, dict) else None
        if not isinstance(reply, str):
            return
        reply = reply[:50000]
        if self.replace_text and reply:
            self.emit("stage", "正在回复")
            self.emit("replace_text", reply)
            self.replace_text = False
            self.shown = reply
        elif not self.replace_text and reply.startswith(self.shown) and len(reply) > len(self.shown):
            if not self.shown:
                self.emit("stage", "正在回复")
            self.emit("text", reply[len(self.shown):])
            self.shown = reply
