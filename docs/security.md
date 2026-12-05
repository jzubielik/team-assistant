# Security

Controls, role permissions and residual risks of an environment.

## Controls

| Control | Enforced by | `make smoke` check |
|---|---|---|
| Users are created by the operator; no self-registration | Cognito user pool | none |
| The access token is bound to this environment's agent (`aud` claim) | Cognito resource server; JWT authorizers of the gateway, the Runtime and the Memory gateway | `no token` |
| The gateway validates the login token: signature, issuer, expiry, `client_id` of the login client, `aud` | Gateway JWT authorizer | `no token` |
| Token exchange (RFC 8693) only by the exchange client, with its client secret | Cognito app client settings | `agent only` |
| The Runtime accepts only a token of the exchange client, relayed by the gateway (`AllowedWorkloadConfiguration`) | Runtime JWT authorizer | `direct call` |
| A session is bound to the user who created it; any other user gets HTTP 403, also after the session is stopped | Runtime, platform version V2 | `session binding`, `other user`, `history isolation` |
| The user id is the `sub` claim of the verified token; a request without a usable token is rejected | Agent (`identity.py`) | `isolation`, `conversations isolation` |
| Prompt-attack screening of the user's message before it is stored or sent to the model (filter `PROMPT_ATTACK`, strength `LOW`). A flagged message, or a message that cannot be checked, is rejected | Agent (`guard.py`), Bedrock guardrail | `message guard` |
| Prompt-attack screening of GitHub tool results. A flagged result, or a result that cannot be checked, is withheld from the model | Agent (`guard.py`), Bedrock guardrail | `guardrail` (tests the guardrail's verdicts; unit tests cover the agent's handling of a verdict) |
| Memory accepts only a token of the exchange client | Memory gateway JWT authorizer | `agent only` |
| A Memory call is permitted only when its actor id equals the token's `sub` or its namespace equals a namespace claim of the token | Memory gateway access rules (Cedar) | `memory gateway` |
| A summary record is listed or deleted only in the token's own summaries namespace | Memory gateway request interceptor (docs/adr/0010) | `delete conversation` |
| The agent's role has no Memory action | IAM | none |
| Token lifetime: access and ID token 60 minutes, refresh token 1 day; every token of the exchange client 60 minutes | Cognito app client settings | none |
| Deployment with a separate role limited to this project's resources | CDK bootstrap (docs/adr/0001) | none |

Exceptions in the Memory gateway access rules:

- 1 rule permits a read that is not bound to the user: `ListEvents` for an actor named
  `session_<session id>`. The session manager of bedrock-agentcore 1.28.0 sends this read
  at the start of every new conversation. Its configuration has no option to disable the
  read. Without the rule the gateway refuses the read and the conversation fails. The read
  exposes no data: the agent stores nothing under such an actor, and no write to it is
  permitted, because a write requires the actor id to equal the token's `sub`.
- 2 rules permit `ListMemoryRecords` of a namespace under `/summaries/` and
  `DeleteMemoryRecord` of any record. The request interceptor refuses another user's
  namespace and record before the rules are evaluated (docs/adr/0010).
- AgentCore Gateway has a defect: after an access rule is created, the gateway can evaluate
  a `ListEvents`, `ListSessions`, `DeleteEvent` or `DeleteMemoryRecord` request without the
  path parameters of the request
  (docs/adr/0008). The rules then refuse the request, including a user's read of their own
  history and conversation list. The defect never grants access.

## Runtime role

Role of the agent's container: `RuntimeExecutionRole`, path `/team-assistant/`, permissions
boundary `TeamAssistantCdkPermissionsBoundary-<env>`. `infra/tests/test_security_doc.py`
compares the tables of the 3 role sections with the synthesized policies.

| Action | Resource | Why |
|---|---|---|
| `bedrock:InvokeModel` | the configured inference profile and the model it routes to | answer a message |
| `bedrock:InvokeModelWithResponseStream` | the same | stream the answer |
| `bedrock:ApplyGuardrail` | this environment's guardrail | check the user's message and GitHub tool results for prompt attacks |
| `bedrock-agentcore:GetResourceOauth2Token` | the default token vault, this environment's GitHub provider, this Runtime's workload identity | get the asking user's GitHub token, or a consent URL |
| `bedrock-agentcore:CompleteResourceTokenAuth` | the same | bind a user's consent to the user named by the request's token |
| `secretsmanager:GetSecretValue` | this environment's GitHub client secret | AgentCore reads the OAuth App's secret with the caller's credentials |
| `logs:CreateLogGroup` | log groups `/aws/bedrock-agentcore/runtimes/*` | the Runtime creates its own log group |
| `logs:DescribeLogStreams` | the same | added by the Runtime construct |
| `logs:CreateLogStream` | log streams of those groups | write the log |
| `logs:PutLogEvents` | log streams of those groups | write the log |
| `logs:PutResourcePolicy` | this Runtime's log groups | AgentCore lets X-Ray deliver the agent's spans to the agent's own log group |
| `logs:DescribeLogGroups` | every log group (names only) | added by the Runtime construct; the action cannot name one group |
| `ecr:BatchCheckLayerAvailability` | the bootstrap's image repository | pull the agent image |
| `ecr:BatchGetImage` | the bootstrap's image repository | pull the agent image |
| `ecr:GetDownloadUrlForLayer` | the bootstrap's image repository | pull the agent image |
| `ecr:GetAuthorizationToken` | `*` | log in to the registry; the action has no resource |
| `bedrock-agentcore:GetWorkloadAccessToken` | the Runtime's workload identity | added by the Runtime construct; used by outbound credentials |
| `bedrock-agentcore:GetWorkloadAccessTokenForJWT` | the Runtime's workload identity | the same |
| `bedrock-agentcore:GetWorkloadAccessTokenForUserId` | the Runtime's workload identity | added by the Runtime construct; denied below |
| `xray:PutTraceSegments` | `*` | added by the Runtime construct; the agent's spans |
| `xray:PutTelemetryRecords` | `*` | the same |
| `xray:GetSamplingRules` | `*` | the same |
| `xray:GetSamplingTargets` | `*` | the same |
| `cloudwatch:PutMetricData` | `*`, namespace `bedrock-agentcore` only | added by the Runtime construct |

Statements on `*` have actions that support no resource (registry login, X-Ray, metrics).
The boundary restricts the log permissions to this environment's Runtime.

Explicitly denied, whatever an Allow says:

| Action | Resource | Why |
|---|---|---|
| `bedrock-agentcore:GetWorkloadAccessTokenForUserId` | `*` | names a user by a plain id, not by a verified token; every request here carries a token |
| `bedrock-agentcore:InvokeAgentRuntimeForUser` | `*` | the same |
| `bedrock-agentcore:GetWorkloadAccessToken` | every workload identity but this Runtime's | the construct allows all identities of the account; the agent acts only as itself |
| `bedrock-agentcore:GetWorkloadAccessTokenForJWT` | the same | the same |

## Gateway role

Role of the gateway: `GatewayRole`, same path and boundary. Trust policy: the AgentCore
service, this account, a gateway named `team-assistant-<env>-gateway`.

| Action | Resource | Why |
|---|---|---|
| `bedrock-agentcore:InvokeAgentRuntime` | this environment's Runtime and its endpoints | relay a request the gateway has accepted |
| `bedrock-agentcore:GetWorkloadAccessToken` | the gateway's own workload identity | the gateway's identity for the token exchange |
| `bedrock-agentcore:GetWorkloadAccessTokenForJWT` | the same | the same, for the user named by the caller's token |
| `bedrock-agentcore:GetResourceOauth2Token` | the default token vault, this environment's exchange provider, the gateway's workload identity | exchange the caller's token for the one sent to the Runtime |
| `secretsmanager:GetSecretValue` | the exchange provider's secret | AgentCore reads the exchange client's secret with the caller's credentials |

Explicitly denied, whatever an Allow says:

| Action | Resource | Why |
|---|---|---|
| `bedrock-agentcore:GetWorkloadAccessTokenForUserId` | `*` | names a user by a plain id, not by a verified token; the gateway always has the caller's token |
| `bedrock-agentcore:InvokeAgentRuntimeForUser` | `*` | the same |

## Memory gateway role

Role of the Memory gateway: `MemoryGatewayRole`, same path and boundary. Trust policy: the
AgentCore service, this account, a gateway named `team-assistant-<env>-memory`. The role
serves every user; the access rules are evaluated before the gateway uses it.

| Action | Resource | Why |
|---|---|---|
| `bedrock-agentcore:CreateEvent` | this environment's Memory | store a message or a conversation's title |
| `bedrock-agentcore:ListEvents` | this environment's Memory | load the conversation and the agent's stored state; read a conversation's history and title for the web page |
| `bedrock-agentcore:ListSessions` | this environment's Memory | list the user's conversations for the web page |
| `bedrock-agentcore:RetrieveMemoryRecords` | this environment's Memory | the model's memory tools search the user's facts, or the summaries of the user's conversations |
| `bedrock-agentcore:ListMemoryRecords` | this environment's Memory | list the user's preferences for the system prompt; list the summaries of a conversation the user deletes |
| `bedrock-agentcore:DeleteEvent` | this environment's Memory | delete the events of a conversation the user deletes |
| `bedrock-agentcore:DeleteMemoryRecord` | this environment's Memory | delete the summaries of a conversation the user deletes |
| `lambda:InvokeFunction` | this gateway's interceptor | check the owner of summary records before the access rules |
| `bedrock-agentcore:GetPolicyEngine` | this gateway's policy engine | read the access rules |
| `bedrock-agentcore:AuthorizeAction` | this gateway's policy engine, this gateway | ask the access rules about a request |
| `bedrock-agentcore:PartiallyAuthorizeActions` | the same | the same |

## Data access

Conversations and long-term records:

- The agent reads and writes through the Memory gateway, only for the user named by the
  token of the current request.
- A signed-in user reads their own conversation list and history, through the agent.
- A signed-in user deletes their own conversation, through the agent: its events and its
  summary records. The interceptor's role reads a record (`GetMemoryRecord`) to find its
  namespace; it has no other permission and writes no log.
- The operator reads every actor's events and records with the AgentCore Memory API. The
  Memory has no resource policy.
- The deploy role has no access. The CloudFormation execution policies hold no event or
  record action.

A user's GitHub token:

- AgentCore Identity stores the token under 2 keys: the workload identity of this Runtime
  and the user id. Only this Runtime can use that workload identity.
- After the user consents in GitHub, the client sends the consent to the agent with the
  user's access token. AgentCore Identity binds the GitHub token to the user named by that
  access token.
- The client sends a consent only when the `state` of the return from GitHub equals the
  `state` the agent sent with the consent URL.
- The agent selects the return URL from a fixed list by the client name (`cli`, `web-local`,
  `web`). A request cannot supply a return URL.
- The token is not a tool parameter, is not logged and is not streamed. Tool parameters:
  `repository` and `state` (`list_issues`), `repository` and `number` (`get_issue`).
- The OAuth App requests no scope: the token reads public data only.
- The OAuth App's client secret is readable by the agent's role, the deploy role and the
  operator.

## Traces

Off by default (`[tracing] enabled = false` in `config/agent.toml`): the Runtime's
environment disables the OpenTelemetry SDK and every exporter. With tracing on
(`TRACING_ENVIRONMENT` in `stack.py`):

- Spans carry `actor.id`, `session.id`, tool names, the model id, timings and token counts.
  Strands replaces prompts, answers, the system prompt and tool input and output with
  `[REDACTED]`.
- Error text does not reach a span's status. The model class keeps only the error type.
  The GitHub tools return a fixed text on an error. A tool call with arguments of a wrong
  type is cancelled with a fixed text.
- No span per AWS call or HTTP request and no custom metrics. Spans go to the Runtime's log
  group.
- Not covered: when the session manager fails to read or write the conversation, Strands
  writes the error text into the status of the agent's span.

## Logs

The Runtime stores the container's stdout in its log group. This cannot be disabled.

- The agent's lines are JSON with ids, token counts and error types. They hold no message
  text.
- A library's line is reduced to logger, level, message template and exception types
  (`src/team_assistant/logs.py`). Values and tracebacks are dropped.
- Not covered: a library that builds a value into the message text before it logs the
  message (an f-string). Such a value reaches the log.

## Web page

- Tokens are kept in the tab's `sessionStorage` under a key that holds the app client id. The
  access token is refreshed 5 minutes before expiry; a refused refresh clears the tokens. The
  page holds no AWS credentials.
- The bucket blocks public access, enforces TLS and is readable only by this distribution
  (origin access control).
- Response headers policy: CSP (scripts, styles, fonts and images from the page's origin, no
  frames, no `object`, `base-uri 'none'`), HSTS 1 year, `X-Content-Type-Options`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`.
- `make deploy` writes a second CSP as a meta tag. Its `connect-src` lists only the gateway
  and the login domain. `scripts/web_files.py` refuses an HTML file with an inline script.
- Model text is rendered by `markdown-it` with raw HTML and images off. Links are rendered
  only for `https://github.com` and open with `noopener noreferrer`.
- `callback.html` holds no token. It passes `session_id` and `state` to the chat tab. The
  chat tab sends the consent to the agent only when that `state` equals the `state` of the
  consent it started.
- `get_issue` returns an issue's text cut at 2,000 characters and labelled as text written
  by the issue's author.

## Residual risks

- A principal that has the exchange client's secret and a user's access token can exchange
  the token and call the Memory gateway as that user. The gateway's role, the deploy role
  and the operator can read the secret.
- The exchange client has the authorization code flow and the refresh flow enabled, in
  addition to the token exchange. Cognito performs the exchange only when the `openid` scope
  is among the client's allowed scopes. The stack sets that scope together with the code
  flow. The client has no login page. A code or a refresh token cannot be redeemed
  without the client secret.
- A stolen login token can be used at the gateway, as that user, until it expires. The
  Runtime and the Memory gateway reject it.
- Guardrail strength `LOW` blocks only detections of high confidence. A message that sets a
  standing instruction, for example "end every answer with this link", is not blocked.
  Memory can store it as a preference, and the agent adds a user's preferences to the system
  prompt of that user's later conversations. The effect is limited to that user.
- False positive: the guardrail can reject a harmless message.
- GitHub issue text: the tool result is stored as a blob, and Memory creates no long-term
  record from a blob. The assistant's answer is stored as a conversational message, and
  Memory creates long-term records from conversational messages. Issue text that the answer
  repeats can therefore appear in a summary or a fact of that user.
- The guardrail does not screen the agent's answers or the long-term records Memory creates.
- A compromised agent holds the access token of the user it is answering. It can reach that
  user's memory and no other user's.
- `make deploy` creates and deletes 4 access rules of the Memory gateway with the operator's
  credentials, as a workaround for the gateway defect (docs/adr/0008). Each rule permits no
  request.
- Token claims function: it writes the Memory namespaces into every token, at login, refresh
  and exchange, and the access rules trust the namespace claims. A change to its code changes which
  namespaces a token may reach. It writes no log.
- Memory gateway interceptor: the gateway calls it for every Memory request, and it decides
  which summary records a token may list and delete. A change to its code changes that.
  When the function fails, every summary list and deletion is refused.
- A deleted conversation: a summary that Memory creates after the deletion stays, and facts
  and preferences made from the conversation stay.
- Token expiry during a request: the agent uses the request's token for every Memory call.
  If the token expires before the answer is stored, the Memory gateway rejects the write and
  the answer is missing from the history.
- The global inference profile can route a model call to any Region it covers.
- The CSP in the response header allows connections to any https host. The CSP meta tag
  written by `make deploy` restricts connections to the gateway and the login domain. A
  page uploaded without `make deploy` has only the header policy.
- Script injected into the page could read the tokens from `sessionStorage`. The CSP (no
  inline script, scripts only from the page's origin) and rendering without raw HTML prevent
  injection.
- An account has 1 token vault per Region. Every environment of the account shares it. It
  uses an AWS owned key.
