# 0002. Cognito user pool as the JWT issuer

Status: accepted

## Context

AgentCore Runtime validates a JWT on every request before the request reaches the agent.
The Runtime requires an issuer with an OpenID Connect discovery document. The agent stores
data per user, so every user needs a stable id that the caller cannot choose. The project
accepts no resource with a fixed monthly fee and no component maintained outside AWS.

## Decision

- **1 Amazon Cognito user pool per environment**, in the stack `TeamAssistant-<env>`. The
  user id is the `sub` claim.
- **Feature plan Essentials with managed login version 2.** Cognito binds an access token
  to a resource (`aud` claim, RFC 8707) only on Essentials or Plus and only with managed
  login.
- **Resource server as the audience.** Its identifier is
  `https://team-assistant-<env>.agent`, without scopes. The URL has no network meaning. A
  client sends the identifier as `resource` in the authorize request. A refreshed token
  keeps its `aud`.
- **Managed login style for the login client** (`AWS::Cognito::ManagedLoginBranding` with
  Cognito's default values). Without a style, the login pages of an app client created
  through the API return HTTP 403.
- **Self-registration disabled.** The operator creates users. The pool has no e-mail or SMS
  configuration, so the project does not depend on SES or SNS.
- **Sign-in by user name.** The pool collects no e-mail address or phone number.
- **Public login client.** It has no client secret, because neither a command-line program
  nor a browser page can keep a secret. It has the authorization code flow (clients add
  PKCE) and the scope `openid`.
- **`ExplicitAuthFlows` of the login client holds only the refresh flow.** When the
  property is not set, Cognito also allows password (SRP) and custom authentication through
  its API.
- **Confidential exchange client** for the token exchange (docs/adr/0004, docs/adr/0009).
- **Prefix domain `ta-<env>-<suffix>`.** The suffix is a random value from `local.mk`, so
  the login address does not hold the account id. A prefix domain needs no certificate.
- **No machine-to-machine client.** The project has no service caller.

## Consequences

- A user who forgets the password needs the operator. The pool has no self-service
  recovery.
- The login page is reachable by anyone who knows the domain.
- A new deployment of an environment creates a new pool. Every user gets a new `sub`, and
  data stored under the earlier `sub` is not reachable.
