# 0009. Agent-only access to Memory and screening of user messages

Status: accepted

## Context

AgentCore Memory creates long-term records from stored conversations and returns the
records in later conversations. Stored text can therefore influence the model in every later
conversation of that user. AWS recommends validating text before the text is stored
(AgentCore Developer Guide, Memory best practices; Well-Architected Agentic AI Lens, AGENTSEC01-BP02).

A check in the agent covers only requests that pass through the agent. A Memory gateway
that accepts login tokens lets any holder of a user's token write to that user's memory
directly. A JWT authorizer cannot be restricted to the agent. A JWT authorizer can require a `client_id`.

## Decision

- **The gateway exchanges the login token as the exchange client**, a confidential app
  client (docs/adr/0004). The issued token keeps the user's `sub` and has the `client_id`
  of the exchange client. The login client has no token exchange flow.
- **The Runtime and the Memory gateway require the `client_id` of the exchange client**
  (`allowedClients`). Only the Runtime's gateway accepts a login token.
- **The agent screens the user's message before the message is stored and before the model
  is called.** The agent uses the guardrail of docs/adr/0007. A flagged message, or a message that
  cannot be checked, ends the request.
- **No other content is screened.** The user's message and GitHub tool results are the only
  external inputs.

## Rejected alternatives

- **Access rule of the Memory gateway that scores every write with Bedrock Guardrails.**
  The rule cannot identify the author of a text. The rule rejects the assistant's answers and
  memory search results that repeat the user's own preferences, after the answer has been
  streamed.
- **Token exchange with an actor token (delegation).** With an actor token the issued token
  also has the `client_id` of the exchange client, so delegation adds nothing to the
  design. Every exchange would need 1 additional token request.
- **Agent calls to the Memory gateway with the agent's IAM role.** The agent's code would
  decide which user a call applies to (docs/adr/0008).

## Consequences

- A principal that holds the exchange client's secret and a user's token can reach that
  user's memory.
- Every message costs 1 `ApplyGuardrail` call.
- When the guardrail is unavailable, the agent rejects every message.
