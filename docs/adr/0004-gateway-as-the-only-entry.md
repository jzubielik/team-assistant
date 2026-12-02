# 0004. AgentCore Gateway as the only entry to the Runtime

Status: accepted · 2026-11-15

## Context

The Runtime checks the user's token itself (docs/adr/0003). The AgentCore security guide
recommends fronting a Runtime with a gateway as its single entry point, which only helps when
the Runtime cannot be reached around it. The agent needs the user's identity in every request:
per-user memory and the user's GitHub token depend on it.

## Decision

- **A gateway without a protocol type** with inbound `CUSTOM_JWT`: the pool's discovery URL,
  the login client, the audience (docs/adr/0002). Clients call
  `<gateway>/agent/invocations` and stop sessions at `<gateway>/agent/stopruntimesession`.
- **One target, the Runtime, with token exchange** (`OAUTH`, `TOKEN_EXCHANGE`): the gateway
  exchanges the caller's token at the user pool (RFC 8693) through a `CustomOauth2` credential
  provider and sends the issued token. Only then does the request carry the gateway in its
  identity chain.
- **The provider authenticates as a confidential app client, the exchange client** (secret
  `team-assistant/<env>/exchange`, set by the stack from the client; `CLIENT_SECRET_POST`).
  The login client cannot exchange tokens. The issued token carries the exchange client's
  `client_id`, the only one the Runtime's authorizer accepts (docs/adr/0009).
- **The Runtime accepts only that gateway** (`AllowedWorkloadConfiguration` with the gateway's
  ARN on its JWT authorizer).

Observed behaviour of Cognito and AgentCore:

- With `JWT_PASSTHROUGH` the gateway adds no identity chain, and the restricted Runtime refuses
  its requests ("Transaction token required").
- Cognito exchanges a token issued to another app client of the pool if the exchanging
  client has `ALLOW_TOKEN_EXCHANGE_IMPERSONATION` and the token's scope (`openid`) among its
  allowed scopes, which requires an OAuth flow and a callback URL on that client. Otherwise
  it returns `invalid_request` or `invalid_grant`.
- Without the client secret, or with a wrong one, Cognito returns `invalid_client`.
- Cognito refuses AgentCore's default subject token type (`...:jwt`); the target sets
  `subject_token_type` to the access-token URN and `audience` in its custom parameters, scope
  `openid`.
- The issued token keeps `sub`, scope, audience, expiry and the claims added by the pool's
  function (docs/adr/0008); `client_id` is the exchanging client's. The agent's identity,
  memory and the GitHub vault are keyed by `sub`.

## Consequences

- A token sent directly to the Runtime is rejected, including an exchanged token
  (`make smoke`, "direct call").
- A login token is accepted only by the gateway, not by the Runtime or the Memory gateway
  (docs/adr/0009).
- One more app client, secret and credential provider.
- Three new Cognito and AgentCore features carry the design (token exchange from 2026-11-12,
  workload restriction, Runtime targets); CDK's validation does not know the exchange flow yet
  and warns at synth.
