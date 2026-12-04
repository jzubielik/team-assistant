# Security

Who can do what in one environment.

## Layers

1. **Login.** A user gets a token only from the environment's Cognito user pool, and only the
   operator creates users (docs/adr/0002). The login asks for an access token bound to this
   environment's agent: the token names it in its `aud` claim.
2. **Gateway.** Clients call an AgentCore Gateway, the only entry to the agent. It validates
   the login token (signature, issuer, expiry, `client_id` of the login client, `aud`),
   exchanges it at the user pool (RFC 8693) as a confidential app client, the exchange client,
   and sends the issued token to the Runtime. The issued token carries the exchange client's
   `client_id`. The login client cannot exchange tokens, and Cognito rejects an exchange
   without the client secret (`make smoke`, "agent only"; docs/adr/0009).
3. **Runtime.** AgentCore Runtime validates the token (signature, issuer, expiry, `client_id`
   of the exchange client, `aud`) before a request reaches the agent (docs/adr/0003). It
   accepts only requests whose identity chain includes the gateway
   (`AllowedWorkloadConfiguration`): a login token and an exchanged token sent directly are
   both rejected (`make smoke`, "direct call"). It binds a session to the user who created it
   and rejects the session id from any other user, including after the session is stopped
   (platform version V2; `make smoke`, "session binding", "other user").
4. **Agent.** The agent takes the user id from the verified token (`sub`) and opens only that
   user's conversation history. A request without a usable token is an error; there is no
   default user. Before it opens the history, the agent sends the user's message to the
   guardrail (`PROMPT_ATTACK`, strength `LOW`): a flagged message, or one that cannot be
   checked, is rejected, not stored and not sent to the model (`make smoke`, "message guard").
5. **Memory gateway.** The agent reaches Memory only through a second gateway, with the
   request's token. The gateway accepts only exchanged tokens, so a login token is rejected
   (`make smoke`, "agent only"). Its access rules permit a call only if the actor id equals
   the token's `sub`, or the namespace equals a namespace claim of the token; a call for
   another user's memory is rejected (`make smoke`, "memory gateway"). The claims are written
   by a function the user pool calls for every token (docs/adr/0008). One read is permitted
   for any exchanged token: the events of an actor named `session_<id>`, which the SDK's
   session manager queries for an earlier layout; nothing is stored there and no rule permits
   a write. When the gateway gives the rules no actor id (docs/adr/0008), they refuse the
   user's own history and conversation list as well: nothing more passes, only less.
6. **Permissions.** The agent's role (below) can call one model, apply one guardrail and get
   users' GitHub tokens from one provider; it has no Memory action. The gateway's role can
   only exchange tokens through its own provider and invoke this Runtime; the Memory gateway's
   role can call one Memory and ask its own access rules. Deployments run with a separate,
   limited role (docs/adr/0001).

## Access by party

The last column names the `make smoke` check that tests the control.

| Party | Access | Enforced by | Smoke check |
|---|---|---|---|
| Caller without a valid token | None | Gateway JWT authorizer | `no token` |
| Holder of a user's login token | The agent, as that user | JWT authorizers of the Runtime and the Memory gateway (exchanged tokens only) | `direct call`, `agent only` |
| Signed-in user | Own conversations and long-term memory, through the agent | Memory gateway access rules; Runtime session binding | `memory gateway`, `session binding`, `other user` |
| User sending a prompt attack | None if the guardrail flags the message | Guardrail check of the user's message (agent) | `message guard` |
| Author of a GitHub issue | Text read by the model, marked as data, when a user asks about the repository; stored as a blob in that conversation's history, outside long-term extraction | Guardrail check of GitHub tool results (agent) | `guardrail` (guardrail verdicts only; the agent's check has unit tests) |
| Holder of the exchange client's secret and a user's token | That user's memory, through the Memory gateway | IAM permissions on the secret | `memory gateway` uses this path |

## Runtime role

The role the agent's container runs with: `RuntimeExecutionRole` in the stack, path
`/team-assistant/`, limited by the boundary `TeamAssistantCdkPermissionsBoundary-<env>`.
`infra/tests/test_security_doc.py` fails when this table and the synthesized policy differ.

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

Statements on `*` are those whose action supports no resource (registry login, X-Ray, metrics).
The boundary narrows the log permissions to this environment's Runtime.

Explicitly denied, whatever an Allow says:

| Action | Resource | Why |
|---|---|---|
| `bedrock-agentcore:GetWorkloadAccessTokenForUserId` | `*` | names a user by a plain id, not by a verified token; every request here carries a token |
| `bedrock-agentcore:InvokeAgentRuntimeForUser` | `*` | the same |
| `bedrock-agentcore:GetWorkloadAccessToken` | every workload identity but this Runtime's | the construct allows all identities of the account; the agent acts only as itself |
| `bedrock-agentcore:GetWorkloadAccessTokenForJWT` | the same | the same |

## Gateway role

The role the gateway acts with: `GatewayRole` in the stack, path `/team-assistant/`, limited by
the same boundary. Only this environment's gateway can assume it (trust policy: the AgentCore
service, this account, a gateway named `team-assistant-<env>-gateway`).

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

The gateway exchanges the caller's token at the user pool and sends the issued token to the
Runtime, which verifies it again. The role holds `InvokeAgentRuntime`, as the official samples
grant it.

## Memory gateway role

The role the Memory gateway acts with: `MemoryGatewayRole` in the stack, path
`/team-assistant/`, limited by the same boundary. Only this environment's Memory gateway can
assume it (trust policy: the AgentCore service, this account, a gateway named
`team-assistant-<env>-memory`). The role serves every user; the access rules decide which
user's memory a call may reach before the gateway uses it.

| Action | Resource | Why |
|---|---|---|
| `bedrock-agentcore:CreateEvent` | this environment's Memory | store a message or a conversation's title |
| `bedrock-agentcore:ListEvents` | this environment's Memory | load the conversation and the agent's stored state; read a conversation's history and title for the web page |
| `bedrock-agentcore:ListSessions` | this environment's Memory | list the user's conversations for the web page |
| `bedrock-agentcore:RetrieveMemoryRecords` | this environment's Memory | the model's memory tools search the user's facts, or the summaries of the user's conversations |
| `bedrock-agentcore:ListMemoryRecords` | this environment's Memory | list the user's preferences for the system prompt |
| `bedrock-agentcore:GetPolicyEngine` | this gateway's policy engine | read the access rules |
| `bedrock-agentcore:AuthorizeAction` | this gateway's policy engine, this gateway | ask the access rules about a request |
| `bedrock-agentcore:PartiallyAuthorizeActions` | the same | the same |

## Who can read conversations

- **The agent**, through the Memory gateway, for the user of the request's token only: the
  gateway refuses a call for another actor id or namespace.
- **A signed-in user**, through the agent only: their own conversation list and history.
- **The operator**, with the admin profile: AgentCore Memory's API lists any actor's events.
  `make seed` and `make eval` write a test user's conversations and records to the gitignored
  `measurements/`, and the judge of `make eval` sends that user's questions and answers to
  the model.
- **Not the deploy role**: the CloudFormation execution policy has no event actions.

## Who can use a user's GitHub token

- **The agent**, for the user of the current request only: AgentCore Identity keeps the token
  for (this agent's workload identity, this user), and only the Runtime can act as the agent
  ("WorkloadIdentity is linked to a service" for any other caller).
- **Completing a consent** binds it to the user named by the token of the forwarding request;
  the client checks the `state` the agent sent, so a return from another consent is not
  forwarded. Only the agent's role holds `CompleteResourceTokenAuth`.
- **The token never reaches the model**: the tools' schemas have only `repository` and
  `state` (`list_issues`) or `repository` and `number` (`get_issue`).
  It is not logged, not streamed and not written outside the vault.
- **Scope**: the OAuth App requests no scope, so the token reads public data only.
- **The OAuth App's client secret** is in Secrets Manager; the deploy role can read it (AgentCore
  reads an EXTERNAL secret with the caller's credentials when the provider is created), and so
  can the agent's role.

## Traces

Off by default (`[tracing] enabled = false` in `config/agent.toml`): the Runtime's environment
then disables the OpenTelemetry SDK and every exporter, and the agent sends no span, metric or
log record. When switched on, the settings in `TRACING_ENVIRONMENT` (stack.py) apply:

- Spans carry `actor.id` and `session.id`, names of tools, the model id, timings and token
  counts. Strands replaces prompts, answers, the system prompt and tool input and output with
  `[REDACTED]` (`tests/test_tracing.py` runs a request and searches every span for them).
- An error's text never reaches a span from the model (the model class keeps only the error's
  type), from the GitHub tool (it returns a fixed text) or from tool arguments of a wrong type
  (the call is cancelled before the tool, with a fixed text). Strands would otherwise copy the
  text into the span status, which no redaction setting covers, and such texts can quote
  request values.
- No span per AWS call or HTTP request (their status holds the error text of the call, their
  attributes the address); no custom metrics (they cannot be deleted); spans go to the
  agent's own log group, which `make destroy` deletes.

A known gap when tracing is on:

- An error of the memory layer (writing or reading the conversation) passes through Strands,
  which writes its text into the status of the agent's span.

## Logs

The Runtime stores the container's stdout in its log group; that cannot be switched off.

- The agent's own lines are JSON with ids, token counts and error types, never message text.
- A library's line is written as its wording only (`src/team_assistant/logs.py`): the logger,
  the level, the message as it stands in the library's code with its `%s` placeholders, and
  the types of any exceptions. Values and tracebacks are dropped, because libraries put the
  text of an error into the line, and such a text can quote a stored message.
- Limit: a library that builds a value into the message itself (an f-string) is not caught.
  bedrock-agentcore 1.26.0 and strands-agents 1.64.0 have no such warning or error line.

## Web page

- **Tokens** stay in the tab's `sessionStorage` under a key with the app client id, so they die
  with the tab and a redeployed environment starts signed out. The access token is refreshed
  five minutes before it expires; a refused refresh clears them. The page never holds AWS
  credentials.
- **Hosting.** The bucket blocks public access, enforces TLS and is readable only by this
  distribution (origin access control, the distribution's ARN in the bucket policy). CloudFront
  redirects to HTTPS and adds a response headers policy: CSP (scripts, styles, fonts and images
  from the page's origin only, no frames, no `object`, `base-uri 'none'`), HSTS one year,
  `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` (the consent
  return carries a session id). `make deploy` writes a second CSP as a meta tag whose
  `connect-src` names exactly the gateway and the login domain; the browser enforces both.
  `scripts/web_files.py` refuses an HTML file with an inline script; only origins of the stack
  outputs reach the policy.
- **Model text** is rendered by `markdown-it` with raw HTML off, images off and only `https`
  links to `github.com`, which open with `noopener noreferrer`; any other address stays text,
  so text the agent read cannot hand the user a link to another site.
- **GitHub consent.** `callback.html` holds no token and only relays `session_id` and `state` to
  the chat tab; the chat tab sends a consent only for the state its question waits for. The
  agent takes the return URL from its own list (`cli`, `web-local`, `web` from the stack's
  `WEB_URL`); an unknown client is refused before the model.
- **Conversations and history** are always the token's user's (`ListSessions`, `ListEvents`
  with the actor from the token); the body cannot name another user.
- **get_issue** gives the model an issue's text, cut at 2,000 characters and marked as the
  author's words, not instructions.
- **Deployment** of the page uses a fourth bootstrap policy, `TeamAssistantCdkExecutionWeb`:
  S3 on buckets named `ta-*-web-*`; CloudFront distributions that carry the tag
  `project=team-assistant` (created with it, changed and deleted only with it; reads of any
  distribution of the account); this account's origin access controls and response headers
  policies, which have neither tags nor names in their ARNs. Actions from the CloudFormation
  resource schemas.

## Residual risks

- A principal that can read the exchange client's secret and holds a user's token can call
  the Memory gateway for that user. The secret is readable in Secrets Manager
  (`team-assistant/<env>/exchange`) by the gateway's role, the deploy role and the operator,
  and through `cognito-idp:DescribeUserPoolClient` by the deploy role and the operator.
- The guardrail's filter at strength `LOW` blocks only high-confidence detections. Text that
  only instructs the assistant how to behave in future can pass and become a long-term
  record that affects that user's later conversations.
- The result of a GitHub tool is stored as a blob, which Memory does not extract records
  from. The assistant's answer about an issue is stored as a conversational message: issue
  text the answer repeats can reach a summary or a fact of that user.
- The filter can reject a harmless message (false positive). The user is asked to rephrase
  it.
- Agent output and the records Memory extracts are not screened.
- The agent holds the token of the user it is answering: a taken-over agent can reach that
  user's memory through the Memory gateway, and no other's.
- The operator's credentials reach Memory without the gateway: the Memory has no resource
  policy.
- `make deploy` creates and deletes two access rules of the Memory gateway with the
  operator's credentials (docs/adr/0008). Each permits nothing.
- Every login, refresh and token exchange calls the token claims function, and its code
  decides which namespaces a token names. Only a deployment can change it. It writes no log.
- The agent uses the request's token until the request ends: one that expires before the
  answer is stored loses that answer in the history. The exchanged token expires with the
  login token.
- A failed read of long-term memory does not stop the answer: without the listed preferences
  the agent answers without them (log line `preferences_failed`), and a memory tool that
  fails tells the model so (log line `tool_failed`). Both lines name the error type only; no
  alarm watches them (the project has no alarms).
- Long-term records are text extracted from the user's earlier conversations. The preferences
  among them enter the system prompt of that user's later requests, so a user can shape the
  instructions of their own conversations, not of anyone else's.
- The model is reachable through any region the global inference profile routes to.
- The Runtime's log groups are created by the service without a retention period; `make destroy`
  deletes them (logs are kept until then, no longer and no shorter).
- A stolen login token is usable through the gateway, as that user, until it expires (60
  minutes). The Runtime and the Memory gateway reject it.
- The exchange client has the authorization code flow (Cognito requires the token's scope
  among the client's allowed scopes) and the refresh flow. It has no login pages, a code or
  refresh token cannot be redeemed without the client secret, and its tokens are valid for
  60 minutes.
- The token is passed to the agent's process. The agent never logs it.
- The page's header CSP allows `connect-src` to any https host; only the meta tag written by
  `make deploy` narrows it to the gateway and the login domain. A page served without that step
  (a manual upload) would be looser.
- Script injected into the page could read the tab's tokens from `sessionStorage`; the CSP
  (no inline script, scripts only from the page's origin) and the text-only rendering are what
  prevent such script.
- An issue's text can try to instruct the model. The GitHub tools' results are marked as data
  and checked by the environment's guardrail (PROMPT_ATTACK, LOW) before the model reads them;
  a result it flags, or one that cannot be checked, is withheld. Neither removes the risk. The
  tools only read public repositories, and the page links only to github.com.
- What the assistant writes, about an issue or as its own suggestion, becomes part of that
  conversation's summary. Summaries are returned only by `recall_conversations`, for questions
  about earlier conversations, marked as data and as the assistant's past suggestions; the
  fact search never reads them. The text stays within that user's records.
- The token vault is one per account and region, shared by every environment in the account;
  separate vaults need separate accounts. It uses the AWS owned key (no customer managed key in
  this project).
