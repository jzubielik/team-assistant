# 0004. AgentCore Gateway as the only entry to the Runtime

Status: accepted

## Context

The Runtime validates the user's token (docs/adr/0003). The AgentCore security guidance
recommends a gateway as the single entry point of a Runtime. A gateway protects the Runtime
only when the Runtime rejects requests that bypass the gateway. The agent needs the user's
identity in every request.

## Decision

- **Gateway without a protocol type, with a `CUSTOM_JWT` authorizer.** The authorizer
  requires the environment's user pool, the login client and the audience. Clients call
  `<gateway>/agent/invocations` and `<gateway>/agent/stopruntimesession`.
- **1 target, the Runtime, with token exchange** (`OAUTH`, `TOKEN_EXCHANGE`). The gateway
  exchanges the caller's token at the user pool (RFC 8693) through a `CustomOauth2`
  credential provider and sends the issued token to the Runtime. A request carries the
  gateway in the identity chain only when the target uses token exchange.
- **The credential provider authenticates as the exchange client**, a confidential app
  client (`CLIENT_SECRET_POST`). The stack writes the client's secret to Secrets Manager.
- **The Runtime accepts only this gateway** (`AllowedWorkloadConfiguration` with the
  gateway's ARN).

## Constraints of Cognito and AgentCore

- With `JWT_PASSTHROUGH` the gateway adds no identity chain. A Runtime with
  `AllowedWorkloadConfiguration` rejects a request without an identity chain. The error
  text is "Transaction token required".
- Cognito exchanges a token issued to another app client of the pool only when the
  exchanging client has `ALLOW_TOKEN_EXCHANGE_IMPERSONATION` and the allowed scopes of the
  exchanging client include the token's scope (`openid`). Otherwise Cognito returns `invalid_request` or
  `invalid_grant`.
- Cognito returns `invalid_client` for an exchange without the client secret or with a
  wrong secret.
- Cognito rejects AgentCore's default subject token type. The target therefore sets 2
  custom parameters: `subject_token_type` (the access-token URN) and `audience`.
- The issued token keeps `sub`, scope, audience, expiry and the claims added by the token
  claims function (docs/adr/0008). The `client_id` of the issued token is the
  `client_id` of the exchange client.

## Consequences

- The design requires 1 additional app client, 1 secret and 1 credential provider.
- The validation in CDK does not know the token exchange flow and prints a warning at
  synthesis.
