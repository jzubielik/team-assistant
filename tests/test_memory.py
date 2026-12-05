"""memory.py: one conversation history per (memory, user, session), through the Memory gateway."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

from botocore.awsrequest import AWSResponse

from team_assistant import memory

MEMORY_ID = "team_assistant_dev_memory-0123456789"
ACTOR = "11111111-2222-3333-4444-555555555555"
SESSION = "s" * 33


class _Body:
    def __init__(self):
        self.data = b"{}"

    def stream(self, *args, **kwargs):
        yield self.read()

    def read(self, *args, **kwargs):
        data, self.data = self.data, b""
        return data


def sent(client) -> list:
    """Make ``client`` answer every request with {} and return the list its requests go to."""
    requests = []

    def answer(request, **kwargs):
        requests.append(request)
        return AWSResponse(request.url, 200, {"content-type": "application/json"}, _Body())

    client.meta.events.register("before-send.bedrock-agentcore.*", answer)
    return requests


def test_gateway_client_calls_the_gateways_memory_target_with_the_users_token():
    client = memory.gateway_client("https://gw-1.gateway.example/mcp", "eu-west-1", "TOKEN")
    requests = sent(client)
    client.list_events(memoryId=MEMORY_ID, actorId=ACTOR, sessionId=SESSION)
    client.retrieve_memory_records(
        memoryId=MEMORY_ID, namespacePath=f"/facts/{ACTOR}/", searchCriteria={"searchQuery": "q"}
    )
    client.create_event(
        memoryId=MEMORY_ID,
        actorId=ACTOR,
        sessionId=SESSION,
        eventTimestamp=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
        payload=[{"blob": "x"}],
    )
    client.delete_event(memoryId=MEMORY_ID, actorId=ACTOR, sessionId=SESSION, eventId="17#ab")
    base = f"https://gw-1.gateway.example/memory/memories/{MEMORY_ID}"
    assert [(r.method, r.url) for r in requests] == [
        ("POST", f"{base}/actor/{ACTOR}/sessions/{SESSION}"),
        ("POST", f"{base}/retrieve"),
        ("POST", f"{base}/events"),
        # Encoded twice: the gateway decodes the path once before it calls Memory.
        ("DELETE", f"{base}/actor/{ACTOR}/sessions/{SESSION}/events/17%2523ab"),
    ]
    for request in requests:
        assert request.headers["Authorization"] == "Bearer TOKEN"
        # Not signed with the agent's role: the gateway takes the token only.
        assert "X-Amz-Date" not in request.headers
        assert "X-Amz-Security-Token" not in request.headers


def test_a_new_sessions_calls_name_the_user_or_an_actor_the_gateway_lets_everyone_read():
    """The actors the access rules must allow (stack.py, _memory_rules): the user, and for
    one read the SDK's earlier layout."""

    class Recording:
        def __init__(self):
            self.calls = []
            self.meta = SimpleNamespace(region_name="eu-west-1")

        def list_events(self, **kwargs):
            self.calls.append(("list_events", kwargs["actorId"]))
            return {"events": []}

        def create_event(self, **kwargs):
            self.calls.append(("create_event", kwargs["actorId"]))
            return {"event": {"eventId": "e-1", "eventTimestamp": kwargs["eventTimestamp"]}}

    client = Recording()
    memory.session_manager(MEMORY_ID, ACTOR, SESSION, "eu-west-1", client)
    assert ("list_events", ACTOR) in client.calls and ("create_event", ACTOR) in client.calls
    others = {call for call in client.calls if call[1] != ACTOR}
    assert others == {("list_events", f"session_{SESSION}")}
