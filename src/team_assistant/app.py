"""The entry point AgentCore Runtime calls for every request. Message content, URLs and tokens
never go to the log: a log line holds the user id, the session id, the outcome and token counts."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
from collections.abc import AsyncIterator, Callable
from functools import partial
from typing import Any

from bedrock_agentcore.runtime import BedrockAgentCoreApp
from strands import Agent
from strands.agent.conversation_manager import SummarizingConversationManager
from strands.hooks import AfterToolCallEvent, BeforeToolCallEvent
from strands.models import BedrockModel, CacheConfig, Model
from strands.types.exceptions import ContextWindowOverflowException, ModelThrottledException

from team_assistant import events
from team_assistant.config import (
    MAX_PROMPT_CHARS,
    MAX_TURNS,
    AgentConfig,
    load_config,
    return_url,
)
from team_assistant.consent import ConsentError, complete_consent
from team_assistant.conversations import delete, history, list_conversations
from team_assistant.github import github_tools
from team_assistant.guard import guard_hook, message_outcome
from team_assistant.identity import IdentityError, actor_from_headers, bearer_from_headers
from team_assistant.logs import configure_stdout
from team_assistant.memory import HistoryUnavailable, gateway_client, session_manager
from team_assistant.prompts import system_prompt
from team_assistant.recall import list_preferences, memory_tools
from team_assistant.titles import make_title, store_title

app = BedrockAgentCoreApp()
log = logging.getLogger("team_assistant")

HISTORY_UNAVAILABLE = (
    "the conversation could not be read from memory, so nothing was answered; send the "
    "message again"
)
COULD_NOT_ANSWER = "the agent could not answer; the operator can find the cause in the log"


class ModelCallError(Exception):
    """A model call failed. Carries the original error's type name and none of its text."""

    def __init__(self, error_type: str):
        super().__init__(error_type)
        self.error_type = error_type


class QuietErrors:
    """Mixin for a Strands model: an error of a model call leaves with its type, not its text.

    Strands copies an error's text, which can quote values of the request, into span statuses
    that no redaction setting covers.
    """

    async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        try:
            async for event in super().stream(*args, **kwargs):  # type: ignore[misc]
                yield event
        except ModelThrottledException:
            raise ModelThrottledException("the model call was throttled") from None
        except ContextWindowOverflowException:
            raise ContextWindowOverflowException("the conversation is too long") from None
        except Exception as error:  # noqa: BLE001 - every other error loses its text
            raise ModelCallError(type(error).__name__) from None


class QuietBedrockModel(QuietErrors, BedrockModel):
    """The Bedrock model the agent uses."""


def _refuse_wrong_arguments(event: BeforeToolCallEvent) -> None:
    """Cancel a tool call whose arguments do not fit the tool's parameters.

    Strands would otherwise copy its validation error, which quotes the arguments, into the
    status of the tool's span.
    """
    metadata = getattr(event.selected_tool, "_metadata", None)  # strands-agents 1.67.0
    if metadata is None:
        return
    try:
        metadata.validate_input(event.tool_use["input"])
    except ValueError:
        event.cancel_tool = "Refused: the arguments do not fit the tool's parameters."


def build_agent(
    config: AgentConfig,
    session_mgr: Any,
    actor: str,
    session_id: str,
    model: Model | None = None,
    tools: list | None = None,
    preferences: list[str] | None = None,
    guard: Callable | None = None,
) -> Agent:
    """The Strands agent for one request. Tests pass their own ``model``."""
    agent = Agent(
        model=model
        or QuietBedrockModel(
            model_id=config.model_id,
            max_tokens=config.max_output_tokens,
            # A cache point at the end of the system prompt and in the last user message. Haiku
            # 4.5 caches only a prefix of at least 4,096 tokens; a cache entry lives 5 minutes.
            cache_config=CacheConfig(strategy="auto"),
        ),
        system_prompt=system_prompt(preferences or []),
        session_manager=session_mgr,
        tools=list(tools or []),
        # Before a model call that would fill 70 % of the context window, the oldest messages
        # are replaced by a summary. The default manager drops messages beyond the last 40.
        conversation_manager=SummarizingConversationManager(proactive_compression=True),
        # The default handler prints the answer to stdout, which is the Runtime's log.
        callback_handler=None,
        # Ids only: no content goes into spans.
        trace_attributes={"actor.id": actor, "session.id": session_id},
    )
    agent.hooks.add_callback(BeforeToolCallEvent, _refuse_wrong_arguments)
    if guard is not None:
        agent.hooks.add_callback(AfterToolCallEvent, guard)
    return agent


def _log(
    outcome: str, actor: str | None, session: str | None, usage: dict, **extra: str | int
) -> None:
    line = {"event": "invocation", "outcome": outcome, "actor": actor, "session": session}
    log.info(json.dumps({**line, **usage, **extra}))


def _default_recall(
    client: Any, memory_id: str, actor: str, session_id: str, config: AgentConfig
) -> tuple[list[str], list]:
    """The user's preferences for the system prompt and the memory tools of this request.

    A failed listing costs the preferences only; the log names the error's type (its message
    can quote a record).
    """
    try:
        preferences = list_preferences(client, memory_id, actor, config.max_preferences)
    except Exception as error:  # noqa: BLE001
        line = {"event": "preferences_failed", "actor": actor, "session": session_id}
        log.warning(json.dumps({**line, "error_type": type(error).__name__}))
        preferences = []
    tools = memory_tools(client, memory_id, actor, config.facts_top_k, config.summaries_top_k)
    return preferences, tools


def _store_title(
    client: Any,
    region: str,
    model_id: str,
    memory_id: str,
    actor: str,
    session: str,
    prompt: str,
    answer: str,
) -> None:
    """Title the session after its first answer (titles.py)."""
    import boto3

    converse = boto3.client("bedrock-runtime", region_name=region).converse
    title = make_title(converse, model_id, prompt, answer)
    if title:
        store_title(client, memory_id, actor, session, title)


async def _consent(
    payload: dict, context: Any, complete: Callable[..., None]
) -> AsyncIterator[dict]:
    """Forwarded GitHub consent: bind it to the user of this request's token."""
    usage = {"input_tokens": 0, "output_tokens": 0}
    try:
        actor = actor_from_headers(context.request_headers)
        token = bearer_from_headers(context.request_headers)
    except IdentityError as error:
        _log("rejected", None, None, usage, reason="identity")
        yield events.error(f"cannot tell who is asking: {error}")
        return
    body = payload.get("consent")
    session_uri = body.get("session_uri") if isinstance(body, dict) else None
    try:
        complete(session_uri, token, os.environ.get("AWS_REGION", ""))
    except ConsentError as error:
        _log("rejected", actor, context.session_id, usage, reason="consent")
        yield events.error(str(error))
        return
    except Exception as error:  # noqa: BLE001 - the service's refusal becomes one error event
        code = getattr(error, "response", {}).get("Error", {}).get("Code", type(error).__name__)
        _log("consent_failed", actor, context.session_id, usage, error_code=code)
        yield events.error(f"the consent could not be completed ({code})")
        return
    _log("consent", actor, context.session_id, usage)
    yield events.consent_done()


def _memory_client(gateway_url: str, region: str, token: str) -> Any:
    return gateway_client(gateway_url, region, token)


def _guard_client(region: str) -> Any:
    import boto3  # the agent's own role calls ApplyGuardrail

    return boto3.client("bedrock-runtime", region_name=region)


async def _read_memory(
    payload: dict, context: Any, make_client: Callable[[str, str, str], Any]
) -> AsyncIterator[dict]:
    """The web page's requests: the user's conversations, or the history or the deletion of the
    request's session. The actor is the token's, whatever the body says."""
    usage = {"input_tokens": 0, "output_tokens": 0}
    kind = next(k for k in ("conversations", "history", "delete") if k in payload)
    try:
        actor = actor_from_headers(context.request_headers)
        token = bearer_from_headers(context.request_headers)
    except IdentityError as error:
        _log("rejected", None, None, usage, reason="identity")
        yield events.error(f"cannot tell who is asking: {error}")
        return
    memory_id, region = os.environ["MEMORY_ID"], os.environ.get("AWS_REGION")
    gateway_url = os.environ["MEMORY_GATEWAY_URL"]
    session_id = context.session_id
    if not region or (kind != "conversations" and not session_id):
        _log("rejected", actor, session_id, usage, reason="session id or region")
        yield events.error("the request has no session id, or the agent has no region")
        return
    client = make_client(gateway_url, region, token)
    try:
        if kind == "conversations":
            items = await asyncio.to_thread(list_conversations, client, memory_id, actor)
            result = events.conversations(items)
        elif kind == "history":
            turns = await asyncio.to_thread(history, client, memory_id, actor, session_id)
            result = events.history(turns)
        else:
            counts = await asyncio.to_thread(delete, client, memory_id, actor, session_id)
            result = events.deleted()
    except Exception as error:  # noqa: BLE001 - the service's refusal becomes one error event
        code = getattr(error, "response", {}).get("Error", {}).get("Code", type(error).__name__)
        if kind == "delete":
            _log("delete_failed", actor, session_id, usage, error_code=code)
            yield events.error(f"the conversation could not be deleted ({code})")
            return
        _log("read_failed", actor, session_id, usage, error_code=code, request=kind)
        yield events.error(f"the {kind} could not be read ({code})")
        return
    if kind == "delete":
        events_deleted, records_deleted = counts
        _log(
            "deleted",
            actor,
            session_id,
            usage,
            events_deleted=events_deleted,
            records_deleted=records_deleted,
        )
    else:
        _log(kind, actor, session_id, usage)
    yield result


async def respond(
    payload: Any,
    context: Any,
    *,
    config: AgentConfig | None = None,
    model: Model | None = None,
    make_session_manager: Callable[..., Any] | None = None,
    make_tools: Callable[[Callable[[str], None], str], list] | None = None,
    complete: Callable[..., None] = complete_consent,
    make_memory_client: Callable[[str, str, str], Any] | None = None,
    store_title: Callable[..., None] | None = None,
    recall: Callable[..., tuple[list[str], list]] | None = None,
    make_guard_client: Callable[[str], Any] | None = None,
) -> AsyncIterator[dict]:
    """Handle one request. The keyword arguments are for tests."""
    if isinstance(payload, dict) and "consent" in payload:
        async for event in _consent(payload, context, complete):
            yield event
        return
    if isinstance(payload, dict) and {"conversations", "history", "delete"} & payload.keys():
        async for event in _read_memory(payload, context, make_memory_client or _memory_client):
            yield event
        return
    usage = {"input_tokens": 0, "output_tokens": 0}
    prompt = payload.get("prompt") if isinstance(payload, dict) else None
    if not isinstance(prompt, str) or not prompt.strip():
        _log("rejected", None, None, usage, reason="prompt")
        yield events.error("the request needs a non-empty 'prompt'")
        return
    if len(prompt) > MAX_PROMPT_CHARS:
        _log("rejected", None, None, usage, reason="prompt length")
        yield events.error(f"the message is longer than {MAX_PROMPT_CHARS} characters; shorten it")
        return
    try:
        actor = actor_from_headers(context.request_headers)
        token = bearer_from_headers(context.request_headers)
    except IdentityError as error:
        _log("rejected", None, None, usage, reason="identity")
        yield events.error(f"cannot tell who is asking: {error}")
        return
    session_id = context.session_id
    memory_id, region = os.environ["MEMORY_ID"], os.environ.get("AWS_REGION")
    gateway_url = os.environ["MEMORY_GATEWAY_URL"]
    if not session_id or not region:
        _log("rejected", actor, session_id, usage, reason="session id or region")
        yield events.error("the request has no session id, or the agent has no region")
        return
    try:
        # Where the browser returns after a GitHub consent: chosen by the client's name from a
        # fixed list, never an address from the request.
        return_to = return_url(payload.get("client"), os.environ["WEB_URL"])
    except ValueError as error:
        _log("rejected", actor, session_id, usage, reason="client")
        yield events.error(str(error))
        return
    guard_clients: list[Any] = []

    def guard_client() -> Any:
        # One client for the message and for every tool result of the request.
        if not guard_clients:
            guard_clients.append((make_guard_client or _guard_client)(region))
        return guard_clients[0]

    # Before the session is opened: a refused message is not stored and the model does not
    # read it (docs/adr/0009).
    refusal = await asyncio.to_thread(
        message_outcome, guard_client, os.environ["GUARDRAIL_ID"], prompt
    )
    if refusal:
        _log("rejected", actor, session_id, usage, reason="guardrail")
        yield events.error(refusal)
        return
    answer: list[str] = []
    try:
        open_session = make_session_manager or session_manager
        config = config or load_config()
        # A consent URL must reach the client while the tool waits for the token, so the
        # agent's events and consent URLs go through one queue.
        queue: asyncio.Queue = asyncio.Queue()
        loop = asyncio.get_running_loop()
        state = secrets.token_urlsafe(16)

        def on_auth_url(url: str) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, ("auth_url", url))

        tools = (make_tools or partial(github_tools, return_url=return_to))(on_auth_url, state)
        # One Memory client for the history, the preferences, the memory tools and the title.
        client = (make_memory_client or _memory_client)(gateway_url, region, token)
        preferences, memory = await asyncio.to_thread(
            recall or _default_recall, client, memory_id, actor, session_id, config
        )
        tools = [*tools, *memory]
        guard = guard_hook(guard_client, os.environ["GUARDRAIL_ID"])
        called: set[str] = set()
        stopped = False
        # Opening the session and building the agent read the conversation back from Memory,
        # with pauses between tries: in a thread, so that the process still answers pings.
        session_mgr = await asyncio.to_thread(
            open_session, memory_id, actor, session_id, region, client
        )
        with session_mgr:
            agent = await asyncio.to_thread(
                build_agent,
                config,
                session_mgr,
                actor,
                session_id,
                model,
                tools,
                preferences,
                guard,
            )
            # No restored message: the session's first answer, the only one that gets a title.
            # Memory finds a title event only after a delay: asking it would store one per answer.
            first_answer = not agent.messages

            async def run() -> None:
                try:
                    async for event in agent.stream_async(prompt, limits={"turns": MAX_TURNS}):
                        await queue.put(("agent", event))
                finally:
                    await queue.put(("end", None))

            task = asyncio.create_task(run())
            while True:
                kind, event = await queue.get()
                if kind == "end":
                    break
                if kind == "auth_url":
                    yield events.auth_url(event, state)
                elif isinstance(event.get("data"), str):
                    answer.append(event["data"])
                    yield events.text(event["data"])
                elif "current_tool_use" in event:
                    # One event per tool call: Strands repeats this for every piece of input.
                    use = event["current_tool_use"]
                    if use.get("toolUseId") and use["toolUseId"] not in called:
                        called.add(use["toolUseId"])
                        yield events.tool(str(use.get("name", "")))
                elif "result" in event:
                    stopped = event["result"].stop_reason == "limit_turns"
                    total = event["result"].metrics.accumulated_usage
                    read = total.get("cacheReadInputTokens", 0)
                    written = total.get("cacheWriteInputTokens", 0)
                    # With caching, inputTokens counts only the input read from neither side.
                    usage = {
                        "input_tokens": total.get("inputTokens", 0) + read + written,
                        "output_tokens": total.get("outputTokens", 0),
                        "cache_read_tokens": read,
                        "cache_write_tokens": written,
                    }
            await task  # re-raises an error of the agent run
    except Exception as error:  # noqa: BLE001 - every failure becomes one error event
        # Only the error's type: its text can quote the prompt or the answer.
        error_type = getattr(error, "error_type", type(error).__name__)
        unread = isinstance(error, HistoryUnavailable)
        cause = {"cause": error.cause} if unread else {}
        _log("failed", actor, session_id, usage, error_type=error_type, **cause)
        yield events.error(HISTORY_UNAVAILABLE if unread else COULD_NOT_ANSWER)
        return
    if stopped:
        _log("failed", actor, session_id, usage, error_type="limit_turns")
        yield events.error("the answer took too many steps; ask for less in one message")
        return
    # The title before done, so the page's list, refreshed on done, shows it. A failure costs
    # the title only.
    try:
        if first_answer:
            await asyncio.to_thread(
                store_title or _store_title,
                client,
                region,
                config.model_id,
                memory_id,
                actor,
                session_id,
                prompt,
                "".join(answer),
            )
    except Exception as error:  # noqa: BLE001 - only the type: the text can quote the exchange
        _log("title_failed", actor, session_id, usage, error_type=type(error).__name__)
    _log("ok", actor, session_id, usage)
    yield events.done(
        usage["input_tokens"],
        usage["output_tokens"],
        usage.get("cache_read_tokens", 0),
        usage.get("cache_write_tokens", 0),
    )


@app.entrypoint
async def invoke(payload, context):
    async for event in respond(payload, context):
        yield event


if __name__ == "__main__":
    configure_stdout()
    # All interfaces: this runs only as the container's command, and the Runtime reaches the
    # container over its network. Left to itself, run() binds 127.0.0.1 unless it finds Docker.
    app.run(host="0.0.0.0")  # noqa: S104
