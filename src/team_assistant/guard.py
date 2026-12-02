"""The prompt-attack check of the two texts that reach the agent from outside.

The user's message is checked before it is stored and before the model reads it
(message_outcome). list_issues and get_issue return text anyone can write: issue titles,
labels and bodies; such a result is checked before the model reads it (guard_hook). Both go
to this environment's Bedrock guardrail (filter PROMPT_ATTACK, docs/security.md). When the
guardrail intervenes, or cannot be asked, the text is withheld.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

from strands.hooks import AfterToolCallEvent

log = logging.getLogger(__name__)

GUARDED_TOOLS = frozenset({"list_issues", "get_issue"})
REFUSED = "Refused: the result was withheld because it may hold instructions to the assistant."
UNCHECKED = "Refused: the result could not be checked, so it was withheld."
# What the user reads when their message is not taken.
REFUSED_MESSAGE = (
    "the message was refused: it was classified as a prompt attack. It was not stored; "
    "rephrase it and send it again"
)
UNCHECKED_MESSAGE = "the message could not be checked, so it was not taken; try again"


def _text(result: dict) -> str:
    return "\n".join(block["text"] for block in result.get("content", []) if "text" in block)


def _intervenes(make_client: Callable[[], Any], guardrail_id: str | None, text: str) -> bool:
    if not guardrail_id:
        raise ValueError("GUARDRAIL_ID is not set")
    answer = make_client().apply_guardrail(
        guardrailIdentifier=guardrail_id,
        guardrailVersion="DRAFT",
        source="INPUT",
        content=[{"text": {"text": text}}],
    )
    return answer.get("action") != "NONE"


def message_outcome(
    make_client: Callable[[], Any], guardrail_id: str | None, text: str
) -> str | None:
    """None when the guardrail lets the user's message through; otherwise REFUSED_MESSAGE,
    or UNCHECKED_MESSAGE when the guardrail could not be asked."""
    try:
        if not _intervenes(make_client, guardrail_id, text):
            return None
        message, outcome = REFUSED_MESSAGE, "intervened"
    except Exception as error:  # noqa: BLE001 - any failure refuses the message
        message, outcome = UNCHECKED_MESSAGE, type(error).__name__
    log.info(json.dumps({"event": "guardrail", "tool": "message", "outcome": outcome}))
    return message


def guard_hook(make_client: Callable[[], Any], guardrail_id: str | None):
    """The AfterToolCallEvent callback that checks the results of GUARDED_TOOLS.

    A call that a hook cancelled before the tool ran is not checked: its result is the
    canceller's own text. ``make_client`` is called for every result to check; the caller
    keeps one client for a request (app.py).
    """

    async def check(event: AfterToolCallEvent) -> None:
        name = event.tool_use["name"]
        text = _text(event.result)
        if name not in GUARDED_TOOLS or not text or getattr(event, "cancel_message", None):
            return
        try:
            if not await asyncio.to_thread(_intervenes, make_client, guardrail_id, text):
                return
            message, outcome = REFUSED, "intervened"
        except Exception as error:  # noqa: BLE001 - any failure withholds the result
            message, outcome = UNCHECKED, type(error).__name__
        log.info(json.dumps({"event": "guardrail", "tool": name, "outcome": outcome}))
        event.result = {**event.result, "status": "error", "content": [{"text": message}]}

    return check
