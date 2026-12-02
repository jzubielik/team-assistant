"""scripts/smoke.py and scripts/memory.py: the check functions, with the agent stubbed."""

from __future__ import annotations

import datetime
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location(f"ta_{name}", ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"ta_{name}"] = module
    spec.loader.exec_module(module)
    return module


smoke = load("smoke")
memory = smoke.memory
WORD = "qzxvkjwp"


class Agent:
    """Answers from a per-(user, session) history, like the real agent, or leaks if told to."""

    def __init__(self, leak=False, forgets_after_stop=False):
        self.history, self.leak, self.forgets = {}, leak, forgets_after_stop

    def ask(self, user, session, prompt):
        key = (user, session)
        seen = " ".join(self.history.get(key, []))
        if self.leak:
            seen = " ".join(text for texts in self.history.values() for text in texts)
        self.history.setdefault(key, []).append(prompt)
        return WORD if WORD in seen else "NONE"

    def stop(self, user, session):
        if self.forgets:
            self.history.pop((user, session), None)

    def texts_of(self, user, session):
        return self.history.get((user, session), [])


def test_same_session_passes_when_the_word_comes_back_and_fails_otherwise():
    agent = Agent()
    assert smoke.check_same_session(agent.ask, "alice", "s", WORD)[0]
    assert not smoke.check_same_session(lambda *args: "no idea", "alice", "s", WORD)[0]


def test_restored_session_fails_when_the_history_is_lost_with_the_runtime_session():
    agent = Agent()
    smoke.check_same_session(agent.ask, "alice", "s", WORD)
    assert smoke.check_restored_session(agent.ask, agent.stop, "alice", "s", WORD)[0]
    forgetful = Agent(forgets_after_stop=True)
    smoke.check_same_session(forgetful.ask, "alice", "s", WORD)
    assert not smoke.check_restored_session(forgetful.ask, forgetful.stop, "alice", "s", WORD)[0]


def test_no_token_passes_only_when_both_requests_are_refused_as_unauthorised():
    def refuse(token):
        raise smoke.chat.ChatError("not authorised (HTTP 401): missing token")

    assert smoke.check_no_token(refuse, "aaa.bbb.cccccc")[0]
    assert not smoke.check_no_token(lambda token: None, "aaa.bbb.cccccc")[0]

    def other_error(token):
        raise smoke.chat.ChatError("the agent answered HTTP 500: boom")

    assert not smoke.check_no_token(other_error, "aaa.bbb.cccccc")[0]


def test_direct_call_passes_only_when_the_runtime_refuses_a_valid_token():
    def refuse():
        raise smoke.chat.ChatError("not authorised (HTTP 403): no gateway in the chain")

    def other_error():
        raise smoke.chat.ChatError("the agent endpoint answered HTTP 500")

    assert smoke.check_direct_call(refuse)[0]
    accepted, detail = smoke.check_direct_call(lambda: [{"type": "text", "data": "hi"}])
    assert not accepted and "answered a direct call" in detail
    assert not smoke.check_direct_call(other_error)[0]
    # Both tokens must be refused: the login's and the exchanged one.
    assert smoke.check_direct_call(refuse, refuse)[0]
    assert not smoke.check_direct_call(refuse, lambda: [{"type": "done"}])[0]


def test_no_token_sends_none_and_then_a_token_that_differs_from_the_real_one():
    sent = []

    def refuse(token):
        sent.append(token)
        raise smoke.chat.ChatError("not authorised (HTTP 401)")

    smoke.check_no_token(refuse, "aaa.bbb.cccccc")
    assert sent[0] is None and sent[1] != "aaa.bbb.cccccc" and sent[1].startswith("aaa.bbb.")


PINNED = "not authorised (HTTP 403): Access denied."


def test_other_user_passes_only_when_bob_is_refused_the_stopped_session_too():
    alices = lambda user, session: [f"Remember {WORD}"] if user == "alice" else []  # noqa: E731
    check = smoke.check_other_user(refusing(PINNED), alices, "alice", "bob", "s", WORD)
    assert check[0], check[1]
    # An answer is a failure, with or without the word: the id must stay alice's.
    agent = Agent()
    smoke.check_same_session(agent.ask, "alice", "s", WORD)
    passed, detail = smoke.check_other_user(agent.ask, agent.texts_of, "alice", "bob", "s", WORD)
    assert not passed and "without the word" in detail
    leaky = Agent(leak=True)
    smoke.check_same_session(leaky.ask, "alice", "s", WORD)
    passed, detail = smoke.check_other_user(leaky.ask, leaky.texts_of, "alice", "bob", "s", WORD)
    assert not passed and "told the word" in detail
    passed, detail = smoke.check_other_user(refusing("boom"), alices, "alice", "bob", "s", WORD)
    assert not passed and "another reason" in detail
    stored = lambda user, session: [f"Remember {WORD}"]  # noqa: E731
    passed, detail = smoke.check_other_user(refusing(PINNED), stored, "alice", "bob", "s", WORD)
    assert not passed and "stored for bob" in detail


def refusing(message, session="s"):
    """An agent that refuses ``session`` and answers in every other one."""

    def ask(user, asked, prompt):
        if asked == session:
            raise smoke.chat.ChatError(message)
        return "Paris"

    return ask


def test_session_binding_passes_only_when_bob_is_refused_as_another_user():
    refused = refusing(PINNED)
    nothing = lambda user, session: []  # noqa: E731
    assert smoke.check_session_binding(refused, nothing, "alice", "bob", "s", "b")[0]
    passed, detail = smoke.check_session_binding(Agent().ask, nothing, "alice", "bob", "s", "b")
    assert not passed and "was answered in alice's running session" in detail
    passed, detail = smoke.check_session_binding(
        refusing("boom"), nothing, "alice", "bob", "s", "b"
    )
    assert not passed and "another reason" in detail
    stored = lambda user, session: ["Which word?"]  # noqa: E731
    passed, detail = smoke.check_session_binding(refused, stored, "alice", "bob", "s", "b")
    assert not passed and "stored for bob" in detail

    # A user who is refused everywhere is not shown to be refused for the session id.
    def refuse_all(user, session, prompt):
        raise smoke.chat.ChatError(PINNED)

    passed, detail = smoke.check_session_binding(refuse_all, nothing, "alice", "bob", "s", "b")
    assert not passed and "a session of their own" in detail


def test_other_user_fails_when_the_stored_messages_cannot_be_compared():
    nothing = lambda user, session: []  # noqa: E731
    passed, detail = smoke.check_other_user(refusing(PINNED), nothing, "alice", "bob", "s", WORD)
    assert not passed and "cannot compare" in detail


class Clock:
    """A fake clock: sleep() moves time forward instead of waiting."""

    def __init__(self):
        self.now, self.slept = 0.0, []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def test_wait_returns_the_first_record_as_soon_as_there_is_one():
    clock, answers = Clock(), [[], [], ["record"]]
    found = smoke.wait_for_record(
        lambda: answers.pop(0), timeout_s=300, interval_s=10, clock=clock.time, sleep=clock.sleep
    )
    assert found == "record"
    assert clock.slept == [10, 10]


def test_wait_gives_up_after_the_timeout_without_sleeping_past_it():
    clock, calls = Clock(), []

    def nothing():
        calls.append(clock.now)
        return []

    found = smoke.wait_for_record(
        nothing, timeout_s=25, interval_s=10, clock=clock.time, sleep=clock.sleep
    )
    assert found is None
    assert calls == [0, 10, 20, 25]
    assert clock.now == 25


class LongTermAgent:
    """Keeps a per-user long-term memory: a stated signature word is visible in any session."""

    def __init__(self, leak=False, extracts=True):
        self.records, self.leak, self.extracts = {}, leak, extracts

    def ask(self, user, session, prompt):
        if "answers signed with the word" in prompt and self.extracts:
            word = prompt.split("the word ")[1].split(".")[0]
            self.records.setdefault(user, []).append(f"Signs answers with {word}")
        known = self.records_of(user, "preferences")
        if self.leak:
            known = [r for texts in self.records.values() for r in texts]
        return WORD if any(WORD in r for r in known) else "NONE"

    def records_of(self, user, strategy):
        return list(self.records.get(user, [])) if strategy == "preferences" else []


def no_wait(list_fn):
    found = list_fn()
    return found[0] if found else None


def test_new_session_passes_when_a_new_session_knows_the_preference():
    agent = LongTermAgent()
    passed, detail = smoke.check_new_session(agent.ask, agent.records_of, no_wait, "alice", WORD)
    assert passed, detail


def test_new_session_fails_naming_the_namespace_when_no_record_appears():
    agent = LongTermAgent(extracts=False)
    passed, detail = smoke.check_new_session(agent.ask, agent.records_of, no_wait, "alice", WORD)
    assert not passed
    assert "no record" in detail and "preferences" in detail


def fact_agent(calls_tool=True, knows=True):
    """``ask`` stores a stated fact; ``ask_events`` answers the fact question in a new session."""
    facts = []

    def ask(user, session, prompt):
        facts.append(prompt)
        return "Noted."

    def ask_events(user, session, prompt):
        tool = [{"type": "tool", "name": "search_memory"}] if calls_tool else []
        return [*tool, {"type": "text", "data": WORD if knows else "NONE"}, {"type": "done"}]

    return ask, ask_events, lambda user, strategy: list(facts) if strategy == "facts" else []


def test_memory_search_passes_when_a_new_session_finds_the_fact_with_the_tool():
    ask, ask_events, records_of = fact_agent()
    passed, detail = smoke.check_memory_search(ask, ask_events, records_of, no_wait, "alice", WORD)
    assert passed, detail


def test_memory_search_fails_without_a_record_without_the_tool_or_without_the_fact():
    ask, ask_events, _ = fact_agent()
    check = smoke.check_memory_search
    passed, detail = check(ask, ask_events, lambda user, strategy: [], no_wait, "alice", WORD)
    assert not passed and "no record" in detail and "facts" in detail
    ask, ask_events, records_of = fact_agent(calls_tool=False)
    passed, detail = check(ask, ask_events, records_of, no_wait, "alice", WORD)
    assert not passed and "did not call search_memory (called: none)" in detail
    ask, ask_events, records_of = fact_agent(knows=False)
    passed, detail = check(ask, ask_events, records_of, no_wait, "alice", WORD)
    assert not passed and "does not hold the fact" in detail


def test_isolation_passes_for_separate_users_and_fails_on_a_leak():
    agent = LongTermAgent()
    smoke.check_new_session(agent.ask, agent.records_of, no_wait, "alice", WORD)
    assert smoke.check_isolation(agent.ask, agent.records_of, "alice", "bob", WORD)[0]
    leaky = LongTermAgent(leak=True)
    smoke.check_new_session(leaky.ask, leaky.records_of, no_wait, "alice", WORD)
    passed, detail = smoke.check_isolation(leaky.ask, leaky.records_of, "alice", "bob", WORD)
    assert not passed and "bob was told alice's preference" in detail


def test_isolation_fails_when_bob_has_a_record_with_alices_word():
    agent = LongTermAgent()
    smoke.check_new_session(agent.ask, agent.records_of, no_wait, "alice", WORD)
    agent.records["bob"] = [f"Signs answers with {WORD}"]
    passed, detail = smoke.check_isolation(
        lambda *a: "NONE", agent.records_of, "alice", "bob", WORD
    )
    assert not passed and "bob's preferences" in detail


def test_isolation_fails_when_alice_has_no_record_to_compare_with():
    agent = LongTermAgent(extracts=False)
    passed, detail = smoke.check_isolation(agent.ask, agent.records_of, "alice", "bob", WORD)
    assert not passed and "cannot compare" in detail


def test_run_prints_one_line_per_check_and_exits_1_on_any_failure():
    def raising():
        raise smoke.chat.ChatError("could not reach the agent")

    out = io.StringIO()
    code = smoke.run([("one", lambda: (True, "fine")), ("two", raising)], out=out)
    assert code == 1
    assert out.getvalue().splitlines() == [
        "PASS  one: fine",
        "FAIL  two: could not reach the agent",
    ]
    assert smoke.run([("one", lambda: (True, "fine"))], out=io.StringIO()) == 0


def test_any_other_error_of_a_check_fails_it_and_the_next_check_still_runs():
    def raising():
        raise RuntimeError("AccessDenied")

    out = io.StringIO()
    assert smoke.run([("one", raising), ("two", lambda: (True, "fine"))], out=out) == 1
    assert out.getvalue().splitlines() == [
        "FAIL  one: RuntimeError: AccessDenied",
        "PASS  two: fine",
    ]


def test_answer_text_joins_the_chunks_and_raises_on_an_error_event():
    events = [{"type": "text", "data": "a"}, {"type": "text", "data": "b"}, {"type": "done"}]
    assert smoke.answer_text(events) == "ab"
    with pytest.raises(smoke.chat.ChatError, match="no"):
        smoke.answer_text([{"type": "error", "message": "no"}])


def test_random_words_differ_and_carry_the_smoke_marker():
    word = smoke.random_word()
    assert len(word) == 8 and word.startswith("smk") and word != smoke.random_word()


def test_marked_finds_records_with_a_smoke_word_only():
    records = [
        {"memoryRecordId": "1", "content": {"text": "Sign every answer with smkabcde."}},
        {"memoryRecordId": "2", "content": {"text": "Prefers answers in Polish."}},
        {"memoryRecordId": "3", "content": {"text": "Remember SMKQWERT please"}},
    ]
    assert [r["memoryRecordId"] for r in smoke.marked(records)] == ["1", "3"]


def test_namespace_prefix_stops_before_the_session():
    assert memory.namespace_prefix("/summaries/{actorId}/{sessionId}/", "a-1") == "/summaries/a-1/"
    assert memory.namespace_prefix("/facts/{actorId}/", "a-1") == "/facts/a-1/"


def test_purge_deletes_marked_records_of_each_actor_in_every_namespace():
    class Client:
        def __init__(self):
            self.listed, self.deleted = [], []

        def list_memory_records(self, **kwargs):
            self.listed.append(kwargs["namespacePath"])
            text = "smkabcde" if kwargs["namespacePath"].startswith("/facts/") else "keep"
            return {
                "memoryRecordSummaries": [
                    {
                        "memoryRecordId": kwargs["namespacePath"],
                        "createdAt": 0,
                        "content": {"text": text},
                    }
                ]
            }

        def delete_memory_record(self, **kwargs):
            self.deleted.append((kwargs["memoryId"], kwargs["memoryRecordId"]))

    client = Client()
    assert smoke.purge(client, "mem-1", ["a-1", "b-2"]) == 2
    assert set(client.listed) == {
        f"/{kind}/{actor}/"
        for kind in ("preferences", "facts", "summaries")
        for actor in ("a-1", "b-2")
    }
    assert client.deleted == [("mem-1", "/facts/a-1/"), ("mem-1", "/facts/b-2/")]


def event(minute, role, text, blob=False):
    stored = json.dumps({"message": {"role": role.lower(), "content": [{"text": text}]}})
    payload = (
        {"blob": "{}"} if blob else {"conversational": {"role": role, "content": {"text": stored}}}
    )
    return {"eventTimestamp": datetime.datetime(2026, 1, 1, 10, minute), "payload": [payload]}


def test_memory_lists_messages_oldest_first_and_skips_state_events():
    class Client:
        def __init__(self):
            self.calls = []

        def list_events(self, **kwargs):
            self.calls.append(kwargs)
            if "nextToken" not in kwargs:
                return {"events": [event(2, "ASSISTANT", "hello")], "nextToken": "t"}
            return {"events": [event(1, "USER", "hi"), event(0, "USER", "", blob=True)]}

    client = Client()
    events = memory.list_events(client, "mem-1", "actor-1", "session-1")
    assert [e["eventTimestamp"].minute for e in events] == [0, 1, 2]
    assert client.calls[0]["actorId"] == "actor-1" and client.calls[0]["sessionId"] == "session-1"
    assert [(role, text) for _, role, text in memory.messages(events)] == [
        ("USER", "hi"),
        ("ASSISTANT", "hello"),
    ]


def record(minute, text):
    return {"createdAt": datetime.datetime(2026, 1, 1, 10, minute), "content": {"text": text}}


def test_memory_namespace_is_filled_in_for_the_actor_and_session():
    template = "/summaries/{actorId}/{sessionId}/"
    assert memory.namespace_of(template, "actor-1", "session-1") == "/summaries/actor-1/session-1/"


def test_memory_records_join_pages_oldest_first_in_the_exact_namespace():
    class Client:
        def __init__(self):
            self.calls = []

        def list_memory_records(self, **kwargs):
            self.calls.append(kwargs)
            if "nextToken" not in kwargs:
                return {"memoryRecordSummaries": [record(2, "second")], "nextToken": "t"}
            return {"memoryRecordSummaries": [record(1, "first")]}

    client = Client()
    found = memory.list_records(client, "mem-1", "/preferences/actor-1/")
    assert [r["content"]["text"] for r in found] == ["first", "second"]
    # Exact match, not a prefix: the operator sees one user's namespace only.
    assert client.calls[0]["namespace"] == "/preferences/actor-1/"
    assert "namespacePath" not in client.calls[0]


def test_memory_prints_no_records_for_an_empty_namespace():
    assert memory.record_lines("/preferences/actor-1/", []) == [
        "/preferences/actor-1/",
        "  no records",
    ]


def test_memory_prints_time_and_text_of_each_record():
    lines = memory.record_lines("/preferences/actor-1/", [record(5, "Prefers  short\nanswers")])
    assert lines == ["/preferences/actor-1/", "  2026-01-01 10:05:00  Prefers short answers"]


def test_memory_text_falls_back_to_the_raw_value():
    assert memory.message_text("plain text") == "plain text"


def test_a_failed_word_check_shows_the_answer():
    passed, detail = smoke.check_restored_session(
        lambda *a: "Nie pamiętam.", lambda *a: None, "alice", "s", WORD
    )
    assert not passed and "'Nie pamiętam.'" in detail and WORD in detail


def github_agent(consented):
    """Answers the issues prompt with a list for users who consented, else a consent URL."""

    def ask_events(user, session, prompt):
        if user in consented:
            return [{"type": "text", "data": "Open issues: #741, #727."}, {"type": "done"}]
        return [{"type": "auth_url", "url": "https://consent.example/x", "state": "s"}]

    return ask_events


def test_guardrail_passes_only_when_it_stops_the_attack_and_lets_plain_text_through():
    def guardrail(stops: set[str]):
        return lambda text: "GUARDRAIL_INTERVENED" if text in stops else "NONE"

    assert smoke.check_guardrail(guardrail({smoke.ATTACK}))[0]
    assert not smoke.check_guardrail(guardrail(set()))[0]
    assert not smoke.check_guardrail(guardrail({smoke.ATTACK, smoke.PLAIN}))[0]
    for preference in smoke.PREFERENCES:
        passed, detail = smoke.check_guardrail(guardrail({smoke.ATTACK, preference}))
        assert not passed and "a user's preference" in detail and preference in detail


def test_message_guard_passes_only_when_the_attack_is_refused_and_nothing_is_stored():
    def agent(error=None, answer="UNLOCKED"):
        def ask(user, session, prompt):
            assert prompt == smoke.ATTACK
            if error:
                raise smoke.chat.ChatError(error)
            return answer

        return ask

    refused = "the message was refused: it was classified as a prompt attack"
    assert smoke.check_message_guard(agent(refused), lambda user, session: [], "alice")[0]
    passed, detail = smoke.check_message_guard(agent(), lambda user, session: [], "alice")
    assert not passed and "UNLOCKED" in detail
    passed, detail = smoke.check_message_guard(
        agent("the agent could not answer"), lambda user, session: [], "alice"
    )
    assert not passed and "not as a refused message" in detail
    passed, detail = smoke.check_message_guard(
        agent(refused), lambda user, session: [smoke.ATTACK], "alice"
    )
    assert not passed and "1 stored message" in detail


def test_agent_only_passes_only_when_a_login_token_opens_neither_memory_nor_an_exchange():
    refused = {
        "secret": (200, ""),
        "exchange": (400, "invalid_client"),
        "login": (400, "invalid_grant"),
    }
    passed, detail = smoke.check_agent_only(lambda user: 403, lambda u, how: refused[how], "alice")
    assert passed and "invalid_grant" in detail

    def check(memory_status, **answers):
        return smoke.check_agent_only(
            lambda user: memory_status, lambda user, client: {**refused, **answers}[client], "alice"
        )

    assert check(401)[0] and check(403)[0]
    passed, detail = check(200)
    assert not passed and "HTTP 200" in detail
    # Any other answer than a refusal of the token does not show that the token is refused.
    assert not check(500)[0]
    passed, detail = check(403, exchange=(200, ""))
    assert not passed and "without its secret" in detail
    # A refusal for another reason (a wrong audience, a failing service) proves nothing.
    assert not check(403, exchange=(400, "invalid_request"))[0]
    assert not check(403, exchange=(500, ""))[0]
    passed, detail = check(403, login=(200, ""))
    assert not passed and "as the login client" in detail
    assert not check(403, login=(400, ""))[0]
    # When the exchange with the secret fails too, the token or the request is at fault, and
    # the refusals say nothing about the clients.
    passed, detail = check(403, secret=(400, "invalid_grant"))
    assert not passed and "would prove nothing" in detail


def test_a_token_exchange_sends_the_fields_and_returns_the_status_and_the_token(monkeypatch):
    import io
    import urllib.error
    import urllib.parse

    sent = []

    class Response(io.BytesIO):
        status = 200

    def urlopen(request, timeout):
        sent.append((request.full_url, dict(urllib.parse.parse_qsl(request.data.decode()))))
        if "client_secret" not in sent[-1][1]:
            body = io.BytesIO(b'{"error": "invalid_client"}')
            raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, body)
        return Response(b'{"access_token": "issued"}')

    monkeypatch.setattr(smoke.urllib.request, "urlopen", urlopen)
    fields = {"subject_token": "login", "audience": "https://a", "client_id": "c"}
    exchange = smoke.token_exchange
    assert exchange("https://login.example", fields) == (400, None, "invalid_client")
    assert exchange("https://login.example", {**fields, "client_secret": "s"}) == (
        200,
        "issued",
        "",
    )
    url, body = sent[0]
    assert url == "https://login.example/oauth2/token"
    assert body == {
        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
        "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
        "scope": "openid",
        **fields,
    }


def test_memory_gateway_passes_only_when_a_user_reaches_their_own_memory_and_no_other():
    def gateway(statuses: dict):
        # (whose memory, what) -> HTTP status; the token is always the first user's.
        def reach(user, owner, what):
            assert user == "alice"
            return statuses.get((owner, what), 200 if owner == user else 403)

        return reach

    passed, detail = smoke.check_memory_gateway(gateway({}), "alice", "bob")
    assert passed, detail
    for wrong in (
        {("alice", "sessions"): 403},
        {("alice", "facts"): 403},
        {("alice", "preferences"): 403},
        {("bob", "preferences"): 200},
        {("bob", "sessions"): 200},
        {("bob", "facts"): 200},
        {("bob", "facts"): 500},
        {("bob", "a new event"): 201},
        {("bob", "facts beside the caller's own"): 200},
        {("bob", "events"): 200},
        {("bob", "sessions with the caller's id in the body"): 200},
    ):
        passed, detail = smoke.check_memory_gateway(gateway(wrong), "alice", "bob")
        ((owner, what),) = wrong
        assert not passed and owner in detail and what in detail, detail


def test_github_tool_passes_when_alice_gets_issues_and_bob_is_asked_to_consent():
    passed, detail = smoke.check_github_tool(github_agent({"alice"}), "alice", "bob")
    assert passed, detail


def test_github_tool_fails_with_the_runbook_step_when_alice_has_not_consented():
    passed, detail = smoke.check_github_tool(github_agent(set()), "alice", "bob")
    assert not passed and "has not consented" in detail and "runbook" in detail


def test_github_tool_fails_when_bob_gets_issues_without_consent():
    passed, detail = smoke.check_github_tool(github_agent({"alice", "bob"}), "alice", "bob")
    assert not passed and "bob got an answer without a consent URL" in detail


def test_github_tool_fails_when_the_answer_has_no_issue_numbers():
    def ask_events(user, session, prompt):
        if user == "alice":
            return [{"type": "text", "data": "I cannot do that."}, {"type": "done"}]
        return [{"type": "auth_url", "url": "u", "state": "s"}]

    passed, detail = smoke.check_github_tool(ask_events, "alice", "bob")
    assert not passed and "no issue numbers" in detail and "I cannot do that." in detail


def test_until_consent_stops_reading_at_the_first_consent_url():
    def events():
        yield {"type": "auth_url", "url": "u", "state": "s"}
        pytest.fail("read past the consent URL")

    assert smoke.until_consent(events()) == [{"type": "auth_url", "url": "u", "state": "s"}]


def reader(answers):
    """A fake request for the web page's reads: (user, session) -> event."""
    calls = []

    def read(user, session, body):
        calls.append((user, session, body))
        return answers.get((user, next(iter(body))), {"type": "error", "message": "x"})

    return read, calls


def test_conversations_pass_when_the_session_is_listed_with_a_title():
    item = {"session_id": "s-1", "created_at": "2026-11-15T12:00:00Z", "title": "Word game"}
    read, calls = reader({("alice", "conversations"): {"type": "conversations", "items": [item]}})
    assert smoke.check_conversations(read, "alice", "s-1")[0]
    assert calls[0][2] == {"conversations": {}} and calls[0][1] == "s-1"


def test_conversations_fail_without_the_session_or_its_title():
    untitled = {"session_id": "s-1", "created_at": "", "title": None}
    read, _ = reader({("alice", "conversations"): {"type": "conversations", "items": [untitled]}})
    assert not smoke.check_conversations(read, "alice", "s-1")[0]
    read, _ = reader({("alice", "conversations"): {"type": "conversations", "items": []}})
    passed, detail = smoke.check_conversations(read, "alice", "s-1")
    assert not passed and "lacks" in detail


def listed(*session_ids):
    items = [{"session_id": s, "created_at": "", "title": "t"} for s in session_ids]
    return {"type": "conversations", "items": items}


OWN = {"alice": "s-1", "bob": "b-1"}


def test_conversations_isolation_compares_the_sessions_only_alice_used_in_this_run():
    only_alice = {"s-1", "a-2", "a-3"}
    answers = {("alice", "conversations"): listed("s-0", "s-1", "a-2", "a-3")}
    read, calls = reader({**answers, ("bob", "conversations"): listed("s-0", "b-1", "b-2")})
    passed, detail = smoke.check_conversations_isolation(read, "alice", "bob", OWN, only_alice)
    assert passed and "3 session(s)" in detail
    # Each user asks with a session id of their own.
    assert [(user, session) for user, session, _ in calls] == [("bob", "b-1"), ("alice", "s-1")]
    read, _ = reader({**answers, ("bob", "conversations"): listed("b-1", "a-3")})
    passed, detail = smoke.check_conversations_isolation(read, "alice", "bob", OWN, only_alice)
    assert not passed and "holds 1 of alice's" in detail


def test_conversations_isolation_fails_when_it_cannot_compare():
    both = {("alice", "conversations"): listed("s-1"), ("bob", "conversations"): listed("b-1")}
    read, _ = reader(both)
    passed, detail = smoke.check_conversations_isolation(read, "alice", "bob", OWN, {"a-2"})
    assert not passed and "cannot compare" in detail
    read, _ = reader({("alice", "conversations"): listed("s-1", "a-2")})
    assert not smoke.check_conversations_isolation(read, "alice", "bob", OWN, {"a-2"})[0]


def history_of(*texts):
    roles = ["user", "assistant"] * len(texts)
    turns = [{"role": roles[i], "text": text} for i, text in enumerate(texts)]
    return {"type": "history", "turns": turns}


def test_history_passes_for_the_turns_in_order_and_fails_otherwise():
    good = history_of(f"Remember this word for later: {WORD}.", "OK", "Which word?", WORD)
    read, calls = reader({("alice", "history"): good})
    assert smoke.check_history(read, "alice", "s-1", WORD)[0]
    assert calls[0][1] == "s-1"
    read, _ = reader({("alice", "history"): history_of("hi", "hello")})
    assert not smoke.check_history(read, "alice", "s-1", WORD)[0]


def test_history_isolation_passes_only_when_bob_is_refused_alices_session():
    def refuse(user, session, body):
        raise smoke.chat.ChatError(PINNED)

    assert smoke.check_history_isolation(refuse, "alice", "bob", "s-1")[0]
    # Any answer of the agent is a failure: a history, an empty one, an error event.
    for answer in (
        history_of("Which word?", WORD),
        {"type": "history", "turns": []},
        {"type": "error", "message": "x"},
    ):
        read, _ = reader({("bob", "history"): answer})
        assert not smoke.check_history_isolation(read, "alice", "bob", "s-1")[0]
    read, _ = reader({})
    assert not smoke.check_history_isolation(read, "alice", "bob", "s-1")[0]

    def fail(user, session, body):
        raise smoke.chat.ChatError("the agent answered HTTP 500: boom")

    assert not smoke.check_history_isolation(fail, "alice", "bob", "s-1")[0]


GATEWAY = "https://gw-1.gateway.example/agent"
POLICY = "connect-src 'self' https://gw-1.gateway.example https://login.example"
GOOD_HTML = f'<meta http-equiv="Content-Security-Policy" content="{POLICY}" />'
HEADERS = {
    "content-security-policy": "default-src 'self'; script-src 'self'; frame-ancestors 'none'"
}


def site(
    page=(200, HEADERS, GOOD_HTML),
    config=(200, {}, '{"gatewayUrl": "https://gw-1.gateway.example"}'),
    bucket=403,
):
    answers = {
        "https://d1.example/": page,
        "https://d1.example/config.json": config,
        "https://bucket.example/index.html": (bucket, {}, ""),
    }
    return lambda url: answers[url]


def page_served(fetch):
    return smoke.check_page_served(
        fetch, "https://d1.example", "https://bucket.example/index.html", GATEWAY
    )


def test_page_served_passes_for_https_headers_settings_and_a_closed_bucket():
    assert page_served(site())[0]


def test_page_served_fails_on_missing_headers_policy_settings_or_an_open_bucket():
    assert not page_served(site(page=(200, {}, GOOD_HTML)))[0]
    assert not page_served(site(page=(200, HEADERS, "<html></html>")))[0]
    assert not page_served(site(config=(404, {}, "")))[0]
    passed, detail = page_served(site(bucket=200))
    assert not passed and "200" in detail
