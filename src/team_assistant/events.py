"""The events the agent streams to its clients. The tests of the agent and of the page's mock
agent (web/mock/scenarios) check every event against ``EVENT_FIELDS``."""

from __future__ import annotations

EVENT_FIELDS: dict[str, frozenset[str]] = {
    "text": frozenset({"type", "data"}),
    "auth_url": frozenset({"type", "url", "state"}),
    "tool": frozenset({"type", "name"}),
    "done": frozenset({"type", "usage"}),
    "error": frozenset({"type", "message"}),
    "consent_done": frozenset({"type"}),
    "conversations": frozenset({"type", "items"}),
    "history": frozenset({"type", "turns"}),
    "deleted": frozenset({"type"}),
}


def text(data: str) -> dict:
    """A piece of the answer."""
    return {"type": "text", "data": data}


def auth_url(url: str, state: str) -> dict:
    """The user must consent in GitHub first; ``state`` comes back with the browser's return."""
    return {"type": "auth_url", "url": url, "state": state}


def tool(name: str) -> dict:
    """The model called a tool; its name only, never its input or result."""
    return {"type": "tool", "name": name}


def done(input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0) -> dict:
    """The answer is complete; the tokens it used. ``input_tokens`` includes the input read from
    and written to the prompt cache."""
    usage = {"input": input_tokens, "output": output_tokens}
    return {"type": "done", "usage": usage | {"cache_read": cache_read, "cache_write": cache_write}}


def error(message: str) -> dict:
    """The request failed; ``message`` never quotes the prompt or the answer."""
    return {"type": "error", "message": message}


def consent_done() -> dict:
    """A forwarded consent was bound to the user."""
    return {"type": "consent_done"}


def conversations(items: list[dict]) -> dict:
    """The user's conversations: ``session_id``, ``created_at``, ``title`` each."""
    return {"type": "conversations", "items": items}


def deleted() -> dict:
    """The conversation of the request's session is deleted."""
    return {"type": "deleted"}


def history(turns: list[dict]) -> dict:
    """The turns of one conversation: ``role`` (user or assistant) and ``text`` each."""
    return {"type": "history", "turns": turns}


def matches(event: object) -> bool:
    """Whether ``event`` has a known type and exactly the fields of that type."""
    if not isinstance(event, dict):
        return False
    fields = EVENT_FIELDS.get(event.get("type"))  # type: ignore[arg-type]
    return fields is not None and set(event) == fields
