# team-assistant

A demonstration agent on Amazon Bedrock AgentCore. A user signs in and talks to an assistant
in the browser or in the terminal. The assistant keeps the history of each conversation. It
remembers the user's preferences and facts in later conversations. It reads GitHub issues
with the user's own GitHub authorization.


https://github.com/user-attachments/assets/41862dc0-2811-4d38-b5fb-035fe27bb614


> **Demonstration project, not a product.** It shows how AgentCore Runtime, Gateway,
> Memory and Identity work together when every request carries the identity of a signed-in
> user. The project has no alarms, no load testing, no backup and no support.

## Capabilities

- **Per-user identity.** The user id is the `sub` claim of a verified Cognito token.
  Conversation history, long-term memory and the GitHub token are stored per user id.
- **Single entry point.** An AgentCore Gateway validates the user's token and exchanges
  the token (OAuth token exchange, RFC 8693). The AgentCore Runtime and the gateway in front
  of AgentCore Memory accept only exchanged tokens.
- **Long-term memory.** AgentCore Memory stores each conversation and creates preferences,
  facts and summaries from the stored conversation. The agent adds the preferences to the
  system prompt. The model searches facts and earlier conversations with 2 tools.
- **User-delegated access to GitHub.** The GitHub tools use the user's GitHub token, which
  AgentCore Identity issues after the user consents in the browser.
- **Prompt-attack screening.** A Bedrock guardrail screens the user's message and the
  results of the GitHub tools.
- **Static web page.** S3 behind CloudFront: sign-in with Cognito, streamed Markdown
  answers, GitHub consent in the chat, list of earlier conversations.
- **Operation through `make`.** Every operation is a `make` target that runs in a pinned
  tool image. `make smoke` runs 19 end-to-end checks of a deployed environment.
  `make destroy` deletes the environment.

## Architecture

```mermaid
flowchart LR
    B[Browser page<br/>S3 + CloudFront] --> G
    C[make chat<br/>terminal] --> G
    B -. sign-in .-> P[Cognito<br/>user pool]
    C -. sign-in .-> P
    G[AgentCore Gateway<br/>checks and exchanges<br/>the token] --> R[AgentCore Runtime<br/>Strands agent]
    R --> MG[AgentCore Gateway<br/>for Memory: checks<br/>the token's user] --> M[AgentCore Memory<br/>history and<br/>long-term records]
    R --> L[Bedrock model]
    R --> GR[Bedrock guardrail<br/>screens the message and<br/>GitHub tool results]
    R --> I[AgentCore Identity<br/>token vault] --> H[GitHub API]
```

Components, settings and the request flow: [docs/architecture.md](docs/architecture.md).

## Design constraints

- **AWS-maintained components.** `strands-agents`, `bedrock-agentcore`, `boto3`,
  `aws-opentelemetry-distro`, `aws-cdk-lib`, `constructs`, the `aws-cdk` command line, and
  `strands-agents-evals` for `make eval`. No community memory back ends, tool packages or
  MCP servers.
- **No client-supplied keys.** No value that a client can set selects a user's data.
- **No long-lived secrets** in the repository, in images or in environment variables.
  Account ids are kept in `local.mk`, which is not committed. Git hooks reject a commit that
  holds a secret or an account id.
- **No fixed monthly fee**, except 2 Secrets Manager secrets that AgentCore requires while
  an environment is deployed.

## Limitations

- No alarms.
- No log retention period: the Runtime's logs are kept until `make destroy`.
- Not tested under load.
- Answers from long-term memory are evaluated only on scripted conversations (`make seed`,
  `make eval`).
- The web page supports desktop browsers only.

## Quick start

Requirements: an AWS account, a GitHub account, Docker, GNU make, the AWS CLI v2 and `uv`.
Full procedure: [docs/runbook.md](docs/runbook.md).

```
cp local.mk.example local.mk
make runner && make hooks && make check
make bootstrap ENV=dev
make arm64 && make deploy ENV=dev
make user ENV=dev USER=alice && make login ENV=dev USER=alice
make chat ENV=dev USER=alice
make smoke ENV=dev
make destroy ENV=dev
```

`make web MOCK=1` serves the page on `http://localhost:5173` with a mock agent, without AWS.

## Repository

| Path | Content |
|---|---|
| `src/team_assistant/` | Agent (Python, Strands) |
| `web/` | Page (TypeScript, Vite, Vitest) |
| `infra/` | Stack and CDK bootstrap (AWS CDK, Python) |
| `scripts/` | Operator tools: sign-in, chat, users, smoke checks, evaluation |
| `docker/` | Agent image and tool runner image |
| `config/agent.toml` | Model, memory and tracing settings |

## Documentation

| Document | Content |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Components, deployed resources, settings, request flow |
| [docs/security.md](docs/security.md) | Controls, role permissions, residual risks |
| [docs/runbook.md](docs/runbook.md) | Operator commands and troubleshooting |
| [docs/adr/](docs/adr/) | Architecture decision records |

## License

[MIT](LICENSE)
