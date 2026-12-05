# 0003. JWT inbound authorizer on the Runtime

Status: accepted

## Context

The agent must know which user sent a request. Only users of the environment may reach the
agent. An AgentCore Runtime accepts either IAM-signed requests or JWT bearer tokens, not
both.

## Decision

- **JWT authorizer** with the environment's user pool as the issuer. The authorizer
  requires the `client_id` of the exchange client (`allowedClients`) and the environment's
  audience (`allowedAudience`). The authorizer validates `client_id` and `aud` when both
  are configured.
- **Gateway required in the identity chain** (`AllowedWorkloadConfiguration`;
  docs/adr/0004).
- **Platform version V2**, named in the stack. On V2 the Runtime binds a session to the
  token issuer and `sub` of the request that created the session.
- **`Authorization` header passed to the agent** (`request_header_configuration`). The
  agent reads the `sub` claim from the header.
- **No IAM invocation path.** With IAM invocation, the header
  `X-Amzn-Bedrock-AgentCore-Runtime-User-Id` lets a caller name any user without proof.

## Consequences

- The agent does not validate the token's signature. The agent relies on the
  Runtime's authorizer.
- An ID token is rejected, because an ID token has no `client_id` claim.
- A client must use a separate session id per user.
