# Architecture

## Parts

```mermaid
flowchart TB
    subgraph client["Operator's computer"]
        browser["Browser: the page"]
        cli["make login / make chat"]
    end
    subgraph aws["AWS account, one environment (TeamAssistant-&lt;env&gt;)"]
        cf["CloudFront"] --> s3["S3 bucket: the page"]
        cognito["Cognito user pool<br/>managed login, issues the access token"]
        gw["AgentCore Gateway<br/>validates the login token, exchanges it,<br/>relays the request"]
        rt["AgentCore Runtime<br/>checks the token and the identity chain,<br/>one container per session"]
        agent["Agent (src/team_assistant, Strands)"]
        mem["AgentCore Memory<br/>events, preferences, facts, summaries"]
        model["Bedrock model"]
        idn["AgentCore Identity<br/>GitHub provider, token vault"]
        guard["Bedrock guardrail<br/>prompt-attack filter"]
        claims["Lambda function<br/>adds the user's Memory namespaces to the token"]
        mgw["AgentCore Gateway for Memory<br/>accepts only exchanged tokens,<br/>applies the access rules"]
    end
    github["GitHub API"]

    browser -->|HTTPS| cf
    browser -->|sign in, PKCE| cognito
    cli -->|sign in, PKCE| cognito
    browser -->|"POST /agent/invocations<br/>Bearer access token"| gw
    cli -->|"POST /agent/invocations<br/>Bearer access token"| gw
    gw -->|token exchange| cognito
    gw --> rt --> agent
    cognito --> claims
    agent -->|"Bearer exchanged token"| mgw --> mem
    agent --> model
    agent -->|user's GitHub token| idn
    agent -->|"user's message, GitHub tool results"| guard
    idn --> github
```

The agent's modules:

| Module | Role |
|---|---|
| `identity.py` | user id = the `sub` claim of the token |
| `memory.py` | history of (user id, session id); the Memory client that calls the Memory gateway with the user's token |
| `recall.py` | the user's preferences for the system prompt; tools `search_memory`, `recall_conversations` |
| `prompts.py` | the system prompt: fixed instructions, then the user's preferences |
| `app.py` | model call, streamed answer |
| `github.py` | tools `list_issues`, `get_issue`, with the user's GitHub token |
| `guard.py` | sends the user's message and GitHub tool results to the guardrail |
| `consent.py` | completes a GitHub consent |
| `conversations.py` | the page's conversation list and history |
| `titles.py` | a title after a session's first answer |
| `config.py` | settings from `config/agent.toml` |
| `events.py` | the stream events sent to the client |
| `logs.py` | log lines of other libraries without their values |

Memory keeps events for 30 days. In the background, three strategies extract
long-term records into `/preferences/{actorId}/`, `/facts/{actorId}/` and
`/summaries/{actorId}/{sessionId}/`. The GitHub client secret and the exchange client's
secret are in Secrets Manager.

## A request, step by step

1. `scripts/chat.py` takes the user's access token from the local cache (refreshing it when it
   is about to expire) and posts `{"prompt": ...}` with a session id to the gateway
   (`<GatewayUrl>/agent/invocations`). The gateway validates the token (pool, login client,
   audience), exchanges it at the user pool as the exchange client and relays the request with
   the issued token; only such a request carries the gateway in its identity chain, which the
   Runtime requires (docs/adr/0009).
2. The Runtime's JWT authorizer checks the token against the user pool, the exchange client
   and the audience (the token must have been issued for this environment's agent).
   A request without a valid token is refused with 401 at the gateway or here.
3. The Runtime routes the request to the container of that session, starting one if needed.
   It binds a session to the user who created it and rejects the session id from any other
   user (HTTP 403).
4. `app.py` validates the prompt (not empty, at most 10,000 characters) and reads the user id
   from the token (`identity.py`). It sends the message to the guardrail (`guard.py`, filter
   `PROMPT_ATTACK`); a flagged message, or one that cannot be checked, ends the request with
   an error event before anything is stored or sent to the model. It then loads the history
   for (user id, session id) from AgentCore Memory (`memory.py`); a failed or empty read of a
   session with stored messages is retried, and a conversation that still cannot be read ends
   the request with an error event. Every call to Memory goes to the Memory gateway with the
   request's token; the gateway accepts only exchanged tokens and permits a call only for that
   user's actor id and namespaces (docs/adr/0008, docs/adr/0009).
5. `recall.py` lists the user's newest preference records (`ListMemoryRecords`, at most
   `max_preferences` from `config/agent.toml`); they go into the system prompt after the fixed
   instructions, so the start of a user's requests stays the same from turn to turn. Facts and
   summaries are not put into the prompt: the model calls `search_memory` with a query it
   writes from the conversation (`RetrieveMemoryRecords` over the user's facts), or, for a
   question about earlier conversations, `recall_conversations` (`RetrieveMemoryRecords` over
   the user's summaries).
   One call returns at most `facts_top_k` facts or `summaries_top_k` summaries
   (`config/agent.toml`). A result that reaches the limit says so and tells the model to
   search again for each part of the question. A summary repeats what the assistant
   answered, so summaries are never returned as facts.
   If a read fails, the request is answered without those records.
6. The Strands agent sends the history and the new message to the model and streams the answer
   back as server-sent events; the session manager stores both messages as events. A request
   gets at most six turns (a model call and the tool calls it asks for); one whose sixth turn
   still asks for a tool ends with an error event. The result of a GitHub tool is checked by the
   guardrail first; a result it flags, or
   one that cannot be checked, is replaced by a refusal before the model reads it. The result
   is stored as a blob: it is restored with the session's history, and Memory extracts no
   long-term record from it. Before a
   model call that would fill 70 % of the model's context window, the agent first replaces
   the oldest messages by a summary the same model writes (one more model call); the summary
   is stored with the agent's state and restored with the session. The stored events, and so
   the history the web page shows, stay complete.
7. Later, outside the request, the three strategies extract long-term records
   from the new events.
8. One log line records the user id, the session id and the token counts; never the content.

## GitHub consent, the first time a user asks for issues

1. The model calls `list_issues`. Its inner function asks AgentCore Identity for the user's
   GitHub token (`requires_access_token`, flow `USER_FEDERATION`, no scope). There is none yet,
   so Identity returns a consent URL; the tool keeps polling the vault for up to 600 s.
2. The agent streams `{"type": "auth_url", "url": ..., "state": ...}` at once.
3. `make chat` listens on `127.0.0.1:8977` and prints the URL. The user consents in GitHub; the
   browser returns to `http://localhost:8977/github/callback` with `session_id` and `state`.
4. The client checks the state and sends `{"consent": {"session_uri": ...}}` to the agent with
   the same user's Cognito token, in a new runtime session.
5. The agent (`consent.py`) calls `CompleteResourceTokenAuth` with its role, naming the user by
   that token. Users have no AWS credentials; only the agent's role can complete a binding.
6. Identity stores the token in the vault for (this agent, this user). The waiting tool gets it,
   calls `GET /repos/{owner}/{repo}/issues` and the answer goes on. Later requests of the same
   user get the token from the vault without consent.

The return URL is registered on the Runtime's workload identity by `make deploy`
(`UpdateWorkloadIdentity`), because CloudFormation has no field for it.

## The web page

1. CloudFront serves the page from a private bucket (only this distribution can read it) with
   fixed security headers; `make deploy` uploads the built page with `config.json` (gateway,
   login domain, app client, audience) and a Content Security Policy meta tag naming exactly
   the gateway and the login domain.
2. The page signs in like `make login`: Cognito's managed login, authorization code with PKCE,
   the agent's audience, the same app client. Tokens stay in the tab's `sessionStorage`.
3. Messages go to `<GatewayUrl>/agent/invocations` with `client: "web"` (`"web-local"` on the
   development server); the answer streams as
   server-sent events and is rendered from Markdown (raw HTML and images off, links only to
   `https://github.com`).
4. `{"conversations": {}}` and `{"history": {}}` ask the agent for the user's sessions
   (`ListSessions`, titles from a title event) and one session's turns (`ListEvents`); no model
   call, the actor is always the token's. After a session's first answer the agent asks the
   model for a short title and stores it in Memory as an event of its own.
5. A GitHub consent spans two tabs: the chat tab keeps the `state`, the consent opens GitHub in
   a new tab, GitHub returns it to `callback.html`, which hands `session_id` and `state` to the
   chat tab over a `BroadcastChannel`; the chat tab sends the consent to the agent only for the
   waiting state. The agent picks the return URL from its own list by the client's name.

## What is deployed where

| Stack | Content | Lifetime |
|---|---|---|
| `team-assistant-cdk-policies`, `TeamAssistantToolkit` | the CDK bootstrap of this project: deploy permissions, assets bucket, image repository | once per account and region |
| `team-assistant-<env>-boundary` | the permissions boundary of the environment's roles | with the environment |
| `TeamAssistant-<env>` | user pool, login client, login domain and style, resource server (the audience), Memory, the guardrail, Runtime, the agent's role, the gateway with its target and role, the exchange client, the token exchange provider and the secret that holds the exchange client's secret, the Memory gateway with its target, role and access rules, the function that adds the Memory namespaces to a token, GitHub credential provider and its client secret; the page's bucket, CloudFront distribution, origin access control and response headers policy | with the environment |
| (none) | the GitHub OAuth App, created by hand in GitHub; the token vault, one per account and region, created by AgentCore | outlast the environment |

## Not built

- Traces are implemented but off by default (docs/security.md, "Traces").
- No alarms and no log retention: logs are kept until `make destroy`.

Operation: docs/runbook.md.
Permissions: docs/security.md. Decisions: docs/adr/.
