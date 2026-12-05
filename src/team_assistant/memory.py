"""Conversation history in AgentCore Memory, one history per user and session. Every call goes to
the Memory gateway with the user's token, not to Memory with the agent's role (docs/adr/0008)."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import boto3
from bedrock_agentcore.memory.integrations.strands.bedrock_converter import (
    AgentCoreMemoryConverter,
)
from bedrock_agentcore.memory.integrations.strands.config import AgentCoreMemoryConfig
from bedrock_agentcore.memory.integrations.strands.session_manager import (
    MAX_FETCH_ALL_RESULTS,
    AgentCoreMemorySessionManager,
)
from botocore import UNSIGNED
from botocore.config import Config
from strands.types.exceptions import SessionException
from strands.types.session import Session, SessionAgent, SessionMessage, SessionType

from team_assistant.config import MEMORY_TARGET
from team_assistant.guard import GUARDED_TOOLS

log = logging.getLogger("team_assistant")

# How often a stored conversation is read before the request fails, and the pause between.
RESTORE_TRIES = 3
RESTORE_WAIT_S = 1.0


class HistoryUnavailable(Exception):
    """A conversation could not be read back. The request fails: nothing is answered without
    the history. ``cause`` is the type name of the last error, never its text."""

    error_type = "history_unavailable"

    def __init__(self, cause: str) -> None:
        super().__init__(cause)
        self.cause = cause


def gateway_client(gateway_url: str, region: str, token: str) -> Any:
    """A Memory client (boto3 ``bedrock-agentcore``) whose requests go to the gateway's Memory
    target, unsigned, with ``token`` as bearer token; only the host of ``gateway_url`` is used."""
    client = boto3.client(
        "bedrock-agentcore",
        region_name=region,
        endpoint_url=f"https://{urlsplit(gateway_url).netloc}/{MEMORY_TARGET}",
        config=Config(signature_version=UNSIGNED),
    )

    def authorize(request, **kwargs) -> None:
        request.headers["Authorization"] = f"Bearer {token}"
        # An event id holds "#" (sent as %23); the gateway decodes the path once before it
        # calls Memory, which then refuses the id. Encoded twice, Memory gets "#".
        request.url = request.url.replace("%23", "%2523")

    client.meta.events.register("before-send.bedrock-agentcore.*", authorize)
    return client


class _Session(boto3.Session):
    """A boto3 session that hands out ``client`` as its Memory client."""

    def __init__(self, client: Any, region: str) -> None:
        super().__init__(region_name=region)
        self._memory_client = client

    def client(self, service_name: str, *args: Any, **kwargs: Any) -> Any:
        if service_name == "bedrock-agentcore":
            return self._memory_client
        return super().client(service_name, *args, **kwargs)


def session_manager(
    memory_id: str, actor_id: str, session_id: str, region: str, client: Any
) -> AgentCoreMemorySessionManager:
    """A session manager for one conversation that calls Memory with ``client``; creating it
    reads the session. As a context manager it writes buffered messages when the request ends."""
    config = AgentCoreMemoryConfig(memory_id=memory_id, actor_id=actor_id, session_id=session_id)
    # The manager builds its clients from the session when it is created.
    return RestoringSessionManager(
        config,
        region_name=region,
        boto_session=_Session(client, region),
        converter=StoredMessages(),
    )


class StoredMessages(AgentCoreMemoryConverter):
    """Stores the result of a GitHub tool as a blob: Memory extracts long-term records from
    conversational payloads only. A result names its call only by id, so the call ids are kept."""

    def __init__(self) -> None:
        self._calls: set[str] = set()
        self._blobs: set[str] = set()

    def message_to_payload(self, session_message: SessionMessage) -> list[tuple[str, str]]:
        payload = super().message_to_payload(session_message)
        for block in session_message.message.get("content", []):
            if block.get("toolUse", {}).get("name") in GUARDED_TOOLS:
                self._calls.add(block["toolUse"]["toolUseId"])
            elif payload and block.get("toolResult", {}).get("toolUseId") in self._calls:
                self._blobs.add(payload[0][0])
        return payload

    def exceeds_conversational_limit(self, message: tuple[str, str]) -> bool:
        return message[0] in self._blobs or super().exceeds_conversational_limit(message)


class RestoringSessionManager(AgentCoreMemorySessionManager):
    """Reads a stored conversation back or fails with HistoryUnavailable. The SDK treats a
    session, agent or message read that finds nothing, or fails, as a new conversation."""

    def _stored(self, session_id: str) -> list[SessionMessage]:
        """The session's messages; an error is raised, not turned into an empty list."""
        events = self.memory_client.list_events(
            memory_id=self.config.memory_id,
            actor_id=self.config.actor_id,
            session_id=session_id,
            max_results=MAX_FETCH_ALL_RESULTS,
        )
        return self.converter.events_to_messages(events)

    def _again(self, what: str, read: Callable[[], Any], wanted: Callable[[Any], bool]) -> Any:
        """``read()`` until ``wanted(result)``, at most RESTORE_TRIES times; the last result if
        none is wanted. An error leaves as HistoryUnavailable: its text can quote a message."""
        result, cause, tries, found = None, None, 0, False
        for attempt in range(RESTORE_TRIES):
            if attempt:
                time.sleep(RESTORE_WAIT_S)
            tries += 1
            try:
                result, cause = read(), None
            except Exception as error:  # noqa: BLE001 - every failure is tried again
                cause = type(error).__name__
                if _refused(error):
                    break
                continue
            found = wanted(result)
            if found:
                break
        if tries > 1 or cause:
            line = {"event": "history_read", "read": what, "tries": tries, "found": found}
            log.warning(json.dumps({**line, "session": self.config.session_id, "cause": cause}))
        if cause:
            raise HistoryUnavailable(cause) from None
        return result

    def read_session(self, session_id: str, **kwargs: Any) -> Session | None:
        if session_id != self.config.session_id:
            return None
        read = AgentCoreMemorySessionManager.read_session
        seen: list[bool] = []  # whether the session has stored messages, asked once

        def expected(found: Session | None) -> bool:
            if found is None and not seen:
                seen.append(bool(self._stored(session_id)))
            return found is not None or not seen[0]

        session = self._again("session", lambda: read(self, session_id, **kwargs), expected)
        if session is None and seen[0]:
            # Messages without the session's record: the record expired before them. With a
            # new one the SDK reads the agent's state and the messages back.
            session = Session(session_id=session_id, session_type=SessionType.AGENT)
            self.create_session(session)
        return session

    def read_agent(self, session_id: str, agent_id: str, **kwargs: Any) -> SessionAgent | None:
        if session_id != self.config.session_id:
            return None
        read = AgentCoreMemorySessionManager.read_agent
        seen: list[bool] = []

        def expected(found: SessionAgent | None) -> bool:
            if found is None and not seen:
                seen.append(bool(self._stored(session_id)))
            return found is not None or not seen[0]

        agent = self._again("agent", lambda: read(self, session_id, agent_id, **kwargs), expected)
        if agent is None and seen[0]:
            # The SDK writes the agent's state with every request, so messages without it
            # mean that it could not be read; and it holds what was cut from the history.
            raise HistoryUnavailable("NoAgentState")
        return agent

    def list_messages(
        self,
        session_id: str,
        agent_id: str,
        limit: int | None = None,
        offset: int = 0,
        **kwargs: Any,
    ) -> list[SessionMessage]:
        if session_id != self.config.session_id:
            raise SessionException(f"session id mismatch: expected {self.config.session_id}")
        # The agent's state was found: no message means a request that died before its first
        # message was stored, so an empty answer is read again.
        messages = self._again("messages", lambda: self._stored(session_id), bool)
        if self.config.filter_restored_tool_context:
            messages = self._filter_restored_tool_context(messages)
        return messages[offset:] if limit is None else messages[offset : offset + limit]


def _refused(error: Exception) -> bool:
    status = getattr(error, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode")
    return status in (401, 403)
