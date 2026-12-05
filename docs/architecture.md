# Architecture

## Components

```mermaid
flowchart TB
    subgraph client["Operator's computer"]
        browser["Browser: the page"]
        cli["make login / make chat"]
    end
    subgraph aws["AWS account, 1 environment (TeamAssistant-&lt;env&gt;)"]
        cf["CloudFront"] --> s3["S3 bucket: the page"]
        cognito["Cognito user pool<br/>managed login, issues the access token"]
        gw["AgentCore Gateway<br/>validates the login token, exchanges it,<br/>relays the request"]
        rt["AgentCore Runtime<br/>checks the token and the identity chain,<br/>1 container per session"]
        agent["Agent (src/team_assistant, Strands)"]
        mem["AgentCore Memory<br/>events, preferences, facts, summaries"]
        model["Bedrock model"]
        idn["AgentCore Identity<br/>GitHub provider, token vault"]
        guard["Bedrock guardrail<br/>prompt-attack filter"]
        claims["Lambda function<br/>adds the user's Memory namespaces to the token"]
        mguard["Lambda function<br/>checks the owner of summary records"]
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
    mgw -->|every request| mguard
    agent --> model
    agent -->|user's GitHub token| idn
    agent -->|"user's message, GitHub tool results"| guard
    idn --> github
```

Modules of the agent (`src/team_assistant/`):

| Module | Responsibility |
|---|---|
| `app.py` | Request handling: validation, guardrail check, model call, streamed answer |
| `identity.py` | User id from the `sub` claim of the request's token |
| `guard.py` | Guardrail check of the user's message and of GitHub tool results |
| `memory.py` | Session manager on the Memory gateway; restoration of a stored conversation; storage of GitHub tool results as blobs |
| `recall.py` | Preferences for the system prompt; tools `search_memory` and `recall_conversations` |
| `prompts.py` | System prompt: fixed instructions followed by the user's preferences |
| `github.py` | Tools `list_issues` and `get_issue`, called with the user's GitHub token |
| `consent.py` | Completion of a GitHub consent |
| `conversations.py` | Conversation list, history and deletion for the web page |
| `titles.py` | Title of a conversation |
| `config.py` | Settings from `config/agent.toml`; constants |
| `events.py` | Events of the answer stream |
| `logs.py` | Reduction of library log lines to their message templates |

## Deployed resources

| Stack | Resources | Lifetime |
|---|---|---|
| `team-assistant-cdk-policies`, `TeamAssistantToolkit` | CDK bootstrap of this project: deploy permissions, assets bucket, image repository | 1 per account and Region |
| `team-assistant-<env>-boundary` | Permissions boundary of the environment's roles | Environment |
| `TeamAssistant-<env>` | User pool with login client, exchange client, login domain, login style and resource server; token claims function; Memory; guardrail; Runtime and its role; gateway with target, role and token exchange provider; Memory gateway with target, role, request interceptor function, policy engine and 6 access rules; GitHub credential provider; secrets `team-assistant/<env>/github` and `team-assistant/<env>/exchange`; page bucket, CloudFront distribution, origin access control, response headers policy | Environment |
| None | GitHub OAuth App (created manually in GitHub); AgentCore token vault (created by AgentCore, 1 per account and Region) | Not removed with the environment |

Memory stores each message as an event under (user id, session id) and deletes an event
`event_expiry_days` days after the event was stored. 3 strategies create long-term records
from conversational events. The strategies run asynchronously, after the events are stored:

| Strategy | Namespace |
|---|---|
| Preferences | `/preferences/{actorId}/` |
| Facts | `/facts/{actorId}/` |
| Summaries | `/summaries/{actorId}/{sessionId}/` |

## Settings

`config/agent.toml`, read by the agent and by the CDK app:

| Key | Range | Effect |
|---|---|---|
| `model_id` | Bedrock inference profile id | Model that answers, writes titles and writes context summaries |
| `max_output_tokens` | Integer | Upper limit of 1 answer, in tokens |
| `tracing.enabled` | `true`, `false` | Spans to the Runtime's log group (docs/security.md, Traces) |
| `memory.event_expiry_days` | 7 to 365 | Retention of conversation events |
| `memory.max_preferences` | 0 to 100 | Newest preference records added to the system prompt |
| `memory.facts_top_k` | 1 to 100 | Facts returned by 1 `search_memory` call |
| `memory.summaries_top_k` | 1 to 100 | Summaries returned by 1 `recall_conversations` call |

Constants in code:

| Constant | Value | Effect |
|---|---|---|
| `MAX_PROMPT_CHARS` (`config.py`) | 10,000 | Maximum length of a user's message |
| `MAX_TURNS` (`config.py`) | 6 | Maximum number of model calls per request |
| `RESTORE_TRIES`, `RESTORE_WAIT_S` (`memory.py`) | 3, 1.0 s | Reads of a stored conversation before the request fails, and the pause between reads |

## Request flow

1. The client sends `POST <GatewayUrl>/agent/invocations` with the body `{"prompt": ...}`,
   the user's access token as a bearer token and a session id.
2. The gateway validates the access token. It exchanges the token at the user pool as the
   exchange client (RFC 8693). The issued token keeps the user's `sub` and has the
   `client_id` of the exchange client. The gateway relays the request to the Runtime with
   the issued token.
3. The Runtime validates the issued token and routes the request to the container of the
   session id. It starts a container when the session has none.
4. The agent validates the prompt: a non-empty string of at most `MAX_PROMPT_CHARS`
   characters. It reads the user id from the token's `sub` claim.
5. The agent sends the message to the guardrail. A flagged message, or a message that cannot
   be checked, ends the request with an error event. Nothing is stored and the model is not
   called.
6. The agent lists the user's newest preference records (`ListMemoryRecords`, at most
   `max_preferences`) and appends the records to the system prompt, after the fixed
   instructions.
   When the listing fails, the request continues without preferences.
7. The session manager reads the history of (user id, session id) from Memory. Every call to
   Memory goes to the Memory gateway with the request's token. The session manager
   repeats a read that fails. It also repeats a read that returns no messages for a session
   that has stored messages. It reads at most `RESTORE_TRIES` times. A conversation that
   cannot be read after the last read ends the request with an error event.
8. The agent calls the model with the history and the new message and streams the answer as
   server-sent events. The session manager stores the user's message and the answer as
   events.
9. After the first answer of a session, the agent requests a short title from the model and
   stores the title as a separate event.
10. The agent writes 1 log line with the user id, the session id and the token counts. The
    input count includes the tokens read from and written to the prompt cache;
    `cache_read_tokens` and `cache_write_tokens` give those parts.

Prompt cache:

- Each model call carries a cache point at the end of the system prompt and a cache point in
  the last user message.
- Bedrock caches the text before a cache point only when that text holds at least 4,096
  tokens for the configured model (Claude Haiku 4.5).
- The system prompt and the tool descriptions hold fewer tokens than 4,096. A cache point
  therefore has effect only in a longer conversation or after a large tool result.
- A cache entry lives 5 minutes after its last use.
- A changed preference changes the system prompt, so the next call writes the cache again.

Tools available to the model during step 8:

- `search_memory(query)` searches the user's facts (`RetrieveMemoryRecords`) and returns at
  most `facts_top_k` records.
- `recall_conversations(query)` searches the summaries of the user's conversations and
  returns at most `summaries_top_k` records, each with the date of its conversation.
  Summaries are returned only by this tool.
- A result that holds the maximum number of records states that more records may exist. A
  search that fails returns a failure notice to the model, and the request continues.
- `list_issues` and `get_issue` call the GitHub API with the user's GitHub token. The agent
  sends each result to the guardrail before the model reads the result. A flagged result, or
  a result that cannot be checked, is replaced by a refusal text.
- The session manager stores a GitHub tool result as a blob. A blob is restored with the
  history of its session. Memory creates no long-term record from a blob.

Limits within a request:

- A turn is 1 model call together with the tool calls that the model requests in that
  call. A request has at most `MAX_TURNS` turns. When the model still requests a tool in
  turn `MAX_TURNS`, the request ends with an error event.
- Before a model call that would fill 70% of the model's context window, the agent replaces
  the oldest messages with a summary written by the model (1 additional model call).
  The summary is stored with the agent's state and restored with the session. The stored
  events stay complete.

## GitHub consent flow

The flow runs the first time a user's request needs the GitHub API.

1. The model calls `list_issues` or `get_issue`. The tool requests the user's GitHub token
   from AgentCore Identity (flow `USER_FEDERATION`, no scope). Identity has no token for the
   user and returns a consent URL. The tool polls Identity for the token for up to 600 s.
2. The agent streams the event `{"type": "auth_url", "url": ..., "state": ...}`.
3. The client shows the URL. The user consents in GitHub. GitHub returns the browser to the
   client's return URL with `session_id` and `state`. `make chat` listens on
   `127.0.0.1:8977` for the return.
4. The client compares `state` with the value from step 2 and sends
   `{"consent": {"session_uri": ...}}` to the agent, with the user's access token, in a new
   Runtime session.
5. The agent calls `CompleteResourceTokenAuth` with the agent's role and the user's access
   token.
6. Identity stores the GitHub token for this Runtime and this user. The waiting tool
   receives the token and calls the GitHub API. Later requests of that user receive the
   token without a consent.

## Web page flow

1. The page signs in through Cognito's managed login. The page uses the authorization code
   flow with PKCE, the login client and the agent's audience.
2. The page sends messages to `<GatewayUrl>/agent/invocations` with `client: "web"`
   (`"web-local"` on the development server) and renders the streamed answer from Markdown.
3. The body `{"conversations": {}}` requests the list of the user's conversations with
   their titles (`ListSessions`). The body `{"history": {}}` requests the messages of 1
   session (`ListEvents`). The body `{"delete": {}}` deletes the events of 1 session
   (`DeleteEvent`) and the summary records of that session (`DeleteMemoryRecord`); facts and
   preferences stay (docs/adr/0010). None of these requests calls the model. The agent takes
   the user id from the token.
4. A GitHub consent uses 2 tabs. The chat tab keeps the `state` and opens the consent URL in
   a new tab. GitHub returns the new tab to `callback.html`, which passes `session_id` and
   `state` to the chat tab over a `BroadcastChannel`. The chat tab sends the consent to the
   agent.
