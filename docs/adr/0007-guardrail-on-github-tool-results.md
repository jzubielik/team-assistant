# 0007. Guardrail on GitHub tool results

Status: accepted

## Context

`list_issues` and `get_issue` return text that any GitHub user can write: issue titles,
labels and bodies. The text of an issue can hold instructions addressed to the assistant. A guardrail
attached to the model call does not cover tool results: the prompt-attack filter does not
evaluate tool results (Bedrock User Guide, "Detect prompt attacks with Amazon Bedrock Guardrails").

The session manager stores a tool result as a conversational event, and AgentCore Memory
creates long-term records from conversational events.

## Decision

- **The agent sends each result of a GitHub tool to the guardrail before the model reads
  the result**: `ApplyGuardrail` with source `INPUT`, called from a Strands
  `AfterToolCallEvent` hook.
- **The guardrail has 1 filter, `PROMPT_ATTACK`, at strength `LOW`**, and no published
  version. The agent uses the working draft.
- **A flagged result, or a result that cannot be checked, is withheld.** The model receives
  a fixed refusal text.
- **A GitHub tool result is stored as a blob.** Memory creates no long-term record from a
  blob, so third-party text does not become a long-term record through the tool result.
- **Only the GitHub tools are covered.** The memory tools return records of the user's own
  conversations.

## Consequences

- Every result of a GitHub tool costs 1 `ApplyGuardrail` call.
- When the guardrail is unavailable, the GitHub tools return no result.
- A result flagged without cause is lost to the user.
- The assistant's answer about an issue is stored as a conversational event. Issue text
  that the answer repeats can still reach a long-term record.
