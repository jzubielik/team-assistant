"""memory.RestoringSessionManager: a stored conversation is read back or the request fails.

The real session manager and a real Strands agent run against a Memory kept in a list. The
Memory can be told to answer one kind of read wrongly: with nothing, or with an error.
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from conftest import FakeModel, collect_events
from team_assistant import app, memory
from team_assistant.config import AgentConfig

CONFIG = AgentConfig("fake-model", 100, 30)
IDS = ("mem-1", "user-1", "session-" + "1" * 30)


class Memory:
    """AgentCore Memory's CreateEvent and ListEvents, newest event first, with the metadata
    filter the SDK uses for the session's record and the agent's state."""

    def __init__(self):
        self.events, self.asked, self.wrong = [], [], {}
        self.meta = SimpleNamespace(region_name="eu-west-1")

    def create_event(self, **kwargs):
        event = {**kwargs, "eventId": f"e-{len(self.events)}"}
        self.events.append(event)
        return {"event": event}

    def list_events(self, **kwargs):
        wanted = {
            f["left"]["metadataKey"]: f["right"]["metadataValue"]
            for f in kwargs.get("filter", {}).get("eventMetadata", [])
        }
        kind = "messages"
        if wanted:
            kind = "agent" if len(wanted) > 1 else "session"
        elif kwargs["actorId"].startswith(("session_", "agent_")):
            kind = "earlier layout"
        self.asked.append(kind)
        answers = self.wrong.get(kind, [])
        if answers:
            answer = answers.pop(0)
            if answer == "error":
                raise ClientError({"Error": {"Code": "ThrottledException"}}, "ListEvents")
            if answer == "refused":
                refusal = {"Error": {"Code": "403"}, "ResponseMetadata": {"HTTPStatusCode": 403}}
                raise ClientError(refusal, "ListEvents")
            return {"events": []}
        found = [
            e
            for e in reversed(self.events)
            if e["actorId"] == kwargs["actorId"]
            and e["sessionId"] == kwargs["sessionId"]
            and all(e.get("metadata", {}).get(k) == v for k, v in wanted.items())
        ]
        return {"events": found}


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch):
    monkeypatch.setattr(memory, "RESTORE_WAIT_S", 0)
    # The SDK also builds a control-plane client it never uses here; building a real one
    # takes seconds.
    monkeypatch.setattr(
        memory._Session, "client", lambda self, *args, **kwargs: self._memory_client
    )


def ask(store: Memory, prompt: str, model=None):
    """One request, as app.respond makes it: a new session manager and a new agent."""
    model = model or FakeModel()
    with memory.session_manager(*IDS, "eu-west-1", store) as manager:
        agent = app.build_agent(CONFIG, manager, IDS[1], IDS[2], model)
        restored = [m["content"][0].get("text") for m in agent.messages]
        asyncio.run(_run(agent, prompt))
    return restored, model


async def _run(agent, prompt):
    async for _ in agent.stream_async(prompt):
        pass


def conversation() -> Memory:
    """A Memory that holds one stored exchange."""
    store = Memory()
    assert ask(store, "Remember the word plum.")[0] == []
    store.asked.clear()
    return store


def test_a_stored_conversation_is_restored_in_a_new_container():
    store = conversation()
    restored, model = ask(store, "Which word?")
    assert restored == ["Remember the word plum.", "Hello, world"]
    assert "plum" in str(model.calls[0]["messages"])


@pytest.mark.parametrize("kind", ["session", "agent"])
@pytest.mark.parametrize("answer", ["empty", "error"])
def test_a_read_that_finds_nothing_for_a_stored_conversation_is_made_again(kind, answer):
    store = conversation()
    store.wrong[kind] = [answer]
    restored, _ = ask(store, "Which word?")
    assert restored == ["Remember the word plum.", "Hello, world"]
    assert store.asked.count(kind) == 2


def test_the_messages_are_read_again_after_an_error():
    store = conversation()
    # The first read of the messages is the SDK's restore: no check precedes it here.
    store.wrong["messages"] = ["error"]
    restored, _ = ask(store, "Which word?")
    assert restored == ["Remember the word plum.", "Hello, world"]


def test_messages_that_come_back_empty_for_a_known_agent_are_read_again(caplog):
    caplog.set_level(logging.WARNING, logger="team_assistant")
    store = conversation()
    # The session's record and the agent's state are found, the messages are not.
    store.wrong["messages"] = ["empty"]
    restored, model = ask(store, "Which word?")
    assert restored == ["Remember the word plum.", "Hello, world"]
    assert "plum" in str(model.calls[0]["messages"])
    line = json.loads(caplog.records[-1].message)
    assert (line["event"], line["read"], line["tries"], line["found"]) == (
        "history_read",
        "messages",
        2,
        True,
    )
    assert line["session"] == IDS[2] and "plum" not in caplog.text


@pytest.mark.parametrize(
    ("kind", "answer", "cause"),
    [
        ("session", "error", "ClientError"),
        ("agent", "empty", "NoAgentState"),
        # The SDK turns an error of this read into "no state".
        ("agent", "error", "NoAgentState"),
        ("messages", "error", "ClientError"),
    ],
)
def test_a_conversation_that_cannot_be_read_fails_the_request_and_stores_nothing(
    kind, answer, cause
):
    store = conversation()
    stored = len(store.events)
    store.wrong[kind] = [answer] * 20
    model = FakeModel()
    with pytest.raises(memory.HistoryUnavailable) as failure:
        ask(store, "Which word?", model)
    # Not answered without the history, and no new record of a session, agent or message.
    assert model.calls == [] and len(store.events) == stored
    assert failure.value.cause == cause and store.asked.count(kind) == memory.RESTORE_TRIES
    # Nothing of the original error travels with it.
    assert failure.value.__cause__ is None and str(failure.value) == cause


def test_a_refusal_of_the_caller_is_not_tried_again():
    store = conversation()
    store.wrong["session"] = ["refused"] * 20
    with pytest.raises(memory.HistoryUnavailable):
        ask(store, "Which word?")
    assert store.asked == ["session"]


def test_a_session_whose_record_is_gone_gets_a_new_one_and_keeps_its_history():
    store = conversation()
    # Records expire one by one, and a session's record is its oldest.
    store.events = [e for e in store.events if "SESSION" not in str(e.get("metadata"))]
    stored = len(store.events)
    restored, model = ask(store, "Which word?")
    assert restored == ["Remember the word plum.", "Hello, world"]
    assert "plum" in str(model.calls[0]["messages"])
    records = [e for e in store.events if "SESSION" in str(e.get("metadata"))]
    assert len(records) == 1 and len(store.events) > stored
    # The next request finds the new record at once.
    store.asked.clear()
    assert len(ask(store, "And again?")[0]) == 4
    assert store.asked.count("session") == 1


def test_messages_that_stay_empty_are_believed_after_the_last_try():
    # A request can die after the agent's state and before its first message is stored.
    store = conversation()
    store.wrong["messages"] = ["empty"] * 20
    restored, model = ask(store, "hi")
    assert restored == [] and len(model.calls) == 1
    assert store.asked.count("messages") == memory.RESTORE_TRIES


def test_a_sessions_title_is_not_taken_for_a_message():
    from team_assistant.titles import store_title

    store = Memory()
    store_title(store, IDS[0], IDS[1], IDS[2], "A title")
    restored, model = ask(store, "hi")
    assert restored == [] and len(model.calls) == 1


def test_a_new_conversation_starts_empty_after_one_look_for_stored_messages():
    store = Memory()
    restored, model = ask(store, "hi")
    assert restored == [] and len(model.calls) == 1
    assert store.asked == ["session", "earlier layout", "messages"]


def test_the_pause_is_made_between_the_tries_only(monkeypatch):
    slept = []
    monkeypatch.setattr(memory, "RESTORE_WAIT_S", 0.5)
    monkeypatch.setattr(memory.time, "sleep", slept.append)
    store = conversation()
    store.wrong["messages"] = ["error"] * 20
    with pytest.raises(memory.HistoryUnavailable):
        ask(store, "Which word?")
    assert slept == [0.5] * (memory.RESTORE_TRIES - 1)


def test_the_user_is_told_that_the_conversation_could_not_be_read(context, agent_env, caplog):
    """app.respond with the real session manager: the error event, the log line, no answer."""
    caplog.set_level(logging.INFO, logger="team_assistant")
    store, model = Memory(), FakeModel()
    actor = "u-1"  # the user of the context fixture

    def request(prompt):
        return collect_events(
            app.respond(
                {"prompt": prompt},
                context,
                config=CONFIG,
                model=model,
                make_tools=lambda on_auth_url, state: [],
                make_memory_client=lambda *args: store,
            )
        )

    assert request("Remember the word plum.")[-1]["type"] == "done"
    assert {e["actorId"] for e in store.events} == {actor}
    stored, calls = len(store.events), len(model.calls)
    store.wrong["messages"] = ["error"] * 20
    assert request("Which word?") == [{"type": "error", "message": app.HISTORY_UNAVAILABLE}]
    assert len(model.calls) == calls and len(store.events) == stored
    line = json.loads(caplog.records[-1].message)
    assert (line["outcome"], line["error_type"], line["cause"]) == (
        "failed",
        "history_unavailable",
        "ClientError",
    )
    # Sent again once Memory answers, the message gets its answer with the history.
    store.wrong.clear()
    assert request("Which word?")[-1]["type"] == "done"
    assert "plum" in str(model.calls[-1]["messages"])


def _tool_turn(tool: str) -> list[dict]:
    call = {"toolUse": {"toolUseId": f"t-{tool}", "name": tool, "input": {}}}
    result = {"toolUseId": f"t-{tool}", "status": "success", "content": [{"text": "#1 A bug"}]}
    return [
        {"role": "assistant", "content": [call]},
        {"role": "user", "content": [{"toolResult": result}]},
    ]


def test_a_github_tool_result_is_stored_as_a_blob_and_read_back():
    from strands.types.session import SessionMessage

    store = Memory()
    turns = [*_tool_turn("list_issues"), *_tool_turn("search_memory")]
    with memory.session_manager(*IDS, "eu-west-1", store) as manager:
        for index, message in enumerate(turns):
            manager.create_message(IDS[2], "default", SessionMessage.from_message(message, index))
        restored = manager.list_messages(IDS[2], "default")
    kinds = [next(iter(event["payload"][0])) for event in store.events[-len(turns) :]]
    # Memory makes long-term records of conversational payloads only: an issue's text, which
    # a third party writes, is kept out of them; the other messages are stored as before.
    assert kinds == ["conversational", "blob", "conversational", "conversational"]
    assert [m.message for m in restored] == turns
