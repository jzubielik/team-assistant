# 0010. Deletion of a conversation by its user

Status: accepted

## Context

Memory stores a conversation as events under (user id, session id). The summary strategy
creates records in `/summaries/<user id>/<session id>/`. The fact and preference strategies
create records in `/facts/<user id>/` and `/preferences/<user id>/`. A fact or preference
record has no session id, and Memory merges statements of several conversations into 1
record.

The Memory API has no operation that deletes a session. `DeleteEvent` deletes 1 event.
`DeleteMemoryRecord` deletes 1 record.

The Memory gateway's access rules (docs/adr/0008) see the path parameters and body fields of
a request (AgentCore Developer Guide, Fine-grained access control for Memory):

- `DeleteEvent` has the actor id in its path. A rule can require that it equals the token's
  `sub`.
- `DeleteMemoryRecord` has only the record id. A rule cannot tell whose record it is.
- Cedar has no prefix test. A rule cannot require that the namespace of `ListMemoryRecords`
  starts with the token's summaries namespace.

A gateway can call a Lambda function before the access rules (request interceptor). For a
Memory target the function receives the path with the record id, the method, the body and,
with `passRequestHeaders`, the token. A response returned by the function reaches the
client, and the gateway calls neither the access rules nor Memory.

## Decision

- **The page deletes a conversation with the body `{"delete": {}}`** in the conversation's
  session. The agent deletes every event of (user id, session id), then every record in
  `/summaries/<user id>/<session id>/`.
- **The conversation list leaves out a session without events.** `ListSessions` still
  returns a session after all its events are deleted. A session with a title has an event;
  a session without a title is checked with 1 `ListEvents` call.
- **Facts and preferences stay.** The page says so before the user confirms.
- **An access rule permits `DeleteEvent` when the actor id equals the token's `sub`**, as
  the other event operations.
- **An access rule permits `ListMemoryRecords` of a namespace under `/summaries/`, and
  another permits `DeleteMemoryRecord`.** The request interceptor `team-assistant-<env>-memory-guard`
  restricts both to the token's own summaries namespace:
  - a list must name a namespace that starts with the `memory_summaries` claim;
  - a deleted record is read with the function's role (`GetMemoryRecord`), and every
    namespace of the record must start with the `memory_summaries` claim.
  - Every other request passes unchanged to the access rules. An error in the function
    refuses the request.
- **`make deploy` creates and deletes a rule for `DeleteEvent` and for
  `DeleteMemoryRecord`**, as for `ListEvents` and `ListSessions` (docs/adr/0008): their
  actor id and record id are path parameters.

## Rejected alternatives

- **Delete only the events.** `recall_conversations` would still return the summaries of a
  deleted conversation.
- **Permit `DeleteMemoryRecord` without an owner check.** A user who learns a record id
  could delete another user's record.
- **Delete facts and preferences of the conversation.** No record names the conversation it
  came from.
- **Agent calls with the agent's IAM role.** The agent's code would decide which user a call
  applies to (docs/adr/0008).

## Consequences

- The gateway calls the function for every Memory request of the agent.
- A summary that Memory creates after the deletion stays. Memory creates a summary about
  1 minute after the conversation's last message.
- A deleted conversation can be part of a fact or a preference of the same user.
