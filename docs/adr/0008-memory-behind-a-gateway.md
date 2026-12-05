# 0008. Memory behind a gateway with per-user access rules

Status: accepted

## Context

The Memory API accepts AWS credentials only, so Memory cannot determine which user a call
is made for. With direct calls, the agent's code alone decided which user's data a request
reached, and the agent's role could reach every user's data. An AgentCore Gateway in front
of Memory validates the user's token and applies access rules to every call (AgentCore
Developer Guide, "Fine-grained access control for Memory").

## Decision

- **Separate gateway for Memory**, with a `CUSTOM_JWT` authorizer. The gateway's only target is the
  connector `agentcore-memory` for the environment's Memory. The gateway calls Memory with
  the gateway's own role (`GATEWAY_IAM_ROLE`). The gateway is separate from the Runtime's gateway,
  because a policy engine refuses every call that no rule permits.
- **Access rules in Cedar, policy engine in mode `ENFORCE`.** A call for events or sessions
  is permitted only when the `actorId` of the call equals the token's `sub`. A call for
  records is permitted only when the namespace of the call equals a namespace claim of the
  token. The rules cover
  only the operations the agent uses.
- **Namespaces as token claims.** A Cedar rule cannot build the string `/facts/<sub>/` from
  `sub`. A Lambda function (pre token generation, event version 2) therefore adds
  `memory_preferences`, `memory_facts` and `memory_summaries` to every access token, at
  login, refresh and token exchange.
- **The agent calls the Memory gateway with the request's token.** The agent uses the boto3
  Memory client with the gateway as the endpoint, no signature and the token as the bearer token.
  The agent's role has no Memory action.

## Gateway defect and workaround

The Developer Guide states that the rules receive `actorId` from the address of the
request. Observed behaviour for `ListEvents` and `ListSessions`:

- After a rule that names the operation is created, the gateway evaluates the operation
  without `actorId`. The comparison with `sub` fails, and the gateway refuses the user's
  own call.
- After a rule that names the operation is deleted, the gateway evaluates the operation
  with `actorId`.

A stack deployment only creates rules. `make deploy` therefore creates and deletes 1 rule
for each of `ListEvents`, `ListSessions`, `DeleteEvent` and `DeleteMemoryRecord`
(docs/adr/0010) after every stack deployment. Each rule
permits no request: the condition of each rule requires a `sub` value that the user pool
never issues.

## Consequences

- Without the workaround step, the agent cannot read a conversation's history or the
  conversation list. A rule created manually for `ListEvents` or `ListSessions` also
  causes the refusal, until the next `make deploy`.
- While the workaround step runs, users' own reads are refused.
- The workaround depends on undocumented behaviour of the service.
- The design adds a Lambda function, a policy engine with 4 rules, a gateway with a target
  and a role, and 1 execution policy.
