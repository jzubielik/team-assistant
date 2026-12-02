# 0009. Agent-only access to Memory and screening of user messages

Status: accepted · 2026-12-02

## Context

AgentCore Memory extracts long-term records from stored conversations and returns them in
later conversations, so stored text can influence the model in all later conversations of
that user. AWS recommends validating text before it is stored (AgentCore developer guide,
Memory best practices; Well-Architected Agentic AI Lens, AGENTSEC01-BP02).

A check in the agent covers only requests that pass through the agent. A Memory gateway that
accepts login tokens lets any holder of a user's token write to that user's memory directly
(docs/adr/0008). A JWT authorizer cannot be restricted to the agent; it can match the token's
`client_id`.

## Decision

- **The gateway exchanges the login token as a confidential app client, the exchange
  client** (docs/adr/0004). The issued token keeps the user's `sub` and carries the exchange
  client's `client_id`. The login client cannot exchange tokens, and Cognito rejects an
  exchange without the client secret.
- **The Runtime and the Memory gateway accept only the exchange client's tokens**
  (`allowedClients`). A login token is accepted by the first gateway only. The Memory
  gateway's access rules are evaluated against `sub` and the namespace claims of the issued
  token (docs/adr/0008).
- **The agent screens the user's message before it is stored and before the model is
  called** (`guard.py`, `message_outcome`): one `ApplyGuardrail` call, with the filter and
  strength used for GitHub tool results (docs/adr/0007). A message longer than 10,000
  characters is rejected first. If the guardrail flags the message or is unavailable, the
  request ends with an error event and nothing is stored.
- **No other content is screened.** The user's message and GitHub tool results are the only
  external inputs. Agent output and the records Memory extracts derive from them.

Rejected:

- **A Memory gateway access rule that scores every write with Bedrock Guardrails.** It
  cannot identify the author of the text: it rejects agent answers and memory search results
  that repeat the user's own preferences, after the answer has been streamed.
- **Delegation with an actor token.** Same `client_id`, one additional token request per
  exchange.
- **The agent calling the Memory gateway with its IAM role.** The agent's code would
  determine which user a call applies to (docs/adr/0008).

## Consequences

- A stolen login token cannot be used against Memory directly.
- The exchange client's secret is a credential: a principal that can read it and holds a
  user's token can call the Memory gateway for that user (docs/security.md, residual risks).
- One additional `ApplyGuardrail` call per message. If the guardrail is unavailable, the
  agent rejects every message.
- The filter at strength `LOW` blocks only high-confidence detections. It can reject a
  harmless message (false positive), and it does not block text that only instructs the
  assistant how to behave in future. Such text, from a user's message or a GitHub issue, can
  become a long-term record of that user (docs/security.md, residual risks).
- `make smoke` tests the controls: "message guard", "agent only".
