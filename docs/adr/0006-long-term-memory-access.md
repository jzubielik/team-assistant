# 0006. Long-term memory access through the system prompt and tools

Status: accepted

## Context

The model needs the user's long-term records in later conversations. Memory holds 3 kinds
of records: preferences, facts and summaries of conversations.

## Decision

- **Preferences are added to the system prompt of every request, without a search.** A
  preference applies to every answer, so a query cannot select the relevant preferences.
- **Facts are returned by a tool, `search_memory`.** The model writes the query from the
  whole conversation. A search with the user's last message alone fails for a follow-up
  question such as "And who owns it?".
- **Summaries are returned by a separate tool, `recall_conversations`**, and never by
  `search_memory`. A summary repeats the assistant's earlier answers. If
  `search_memory` returned a summary, the model would read an earlier guess of the assistant
  as a statement of the user.
- **A request has a turn limit** (`MAX_TURNS`), because the model can request
  searches without end.
- **The tools have no user parameter.** The agent takes the user id from the verified
  token, so the model cannot request another user's records.

Mechanism and limits: docs/architecture.md, "Request flow".

## Consequences

- A message that needs a fact takes at least 2 model calls. The first model call requests
  the search. The second model call answers with the result of the search.
- A fact reaches the answer only when the model calls the tool.
- The summary search ranks by content, not by date. A summary of a given day is returned
  only when that summary is among the closest `summaries_top_k` records.
- Memory creates a summary after the conversation, so `recall_conversations` can miss the
  most recent part of a conversation.
