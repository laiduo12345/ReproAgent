from reproagent.infrastructure.agent.adapters import AgentTurn


def json_text(reply: AgentTurn) -> str:
    text = (reply.text or "").strip()
    lines = text.splitlines()
    if len(lines) >= 3 and lines[0].casefold() in {"```json", "```"} and lines[-1] == "```":
        return "\n".join(lines[1:-1])
    return text
