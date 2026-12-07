# Agent and background jobs

Updated: 2026-11-17

## Target model

ARIA works as a controlled personal agent:

1. understand the goal
2. load context
3. plan the step
4. decide safety
5. execute
6. summarize the result
7. show the evidenced result transparently

LLMs help with meaning, planning, summarization, and review. Safety, guardrails, runtime, validation, normalization, and fallbacks stay controlled system layers.

Longer processes can continue as a background job. In the job panel they can be paused at loop boundaries, resumed, corrected or cancelled. A correction is applied to the running job as a new user message after the last tool result. Steps that need confirmation use the same confirmation kernel there as a short chat turn.

## Details and trace

Chat Details can include `operator_trace` lines. They summarize existing debug/runtime signals into readable phases:

- **understanding**: what ARIA understood from the prompt
- **context**: which local or external sources were loaded
- **draft/policy**: which action was planned and which safety decision was made
- **runtime**: which runtime actually executed
- **result**: what the runtime returned
- **summary**: answer and runtime completion
- **learning**: review/context learning only, not automatic policy changes

Depending on the request, only some of these phases appear. The status, steps, tokens and cost of a background job are shown in the job panel.

The trace is observability, not permission. It does not replace guardrails and does not execute actions by itself.

## Actions and guardrails

Read-only actions such as SSH server checks (admin only, policy-approved commands only) and RSS, file, mail, calendar or notes access run directly when policy and guardrails allow them. HTTP API requests always require confirmation.

All mutating actions (for example sending messages, calling webhooks, writing files, effectful SSH commands, saving notes, saving or forgetting memory, starting an update) need your explicit confirmation; policy and SSH guardrails can additionally block them.

Every run has a step budget. In the job panel you can extend it ("… more steps") or end the run with "Finish now".

## Context sources

Depending on the prompt, ARIA can combine:

- Memory and preferences
- documents and document inventory
- Notes
- connections and their metadata
- recipes and learned experience
- web search when current public information is needed

Current product/version questions should prefer web freshness and official sources. Local documents remain relevant when the prompt explicitly asks about the local document store.

MCP tools appear only for explicitly enabled servers. Untrusted, mutating or not read-only-annotated tools go through confirmation. A server marked as trusted may run tools without confirmation, so this setting is a deliberate security boundary.

## Learning

Learned patterns are planner context and review material. They must not bypass guardrails. Multi-target or side-effect experience stays cautious and must be reviewed deliberately before becoming an executable recipe.

## Useful update tests

- ask a read-only server question and inspect Details for context, runtime, and result
- plan a confirmation-required action and do not execute it
- ask a current product question and check sources
- ask a local document inventory question and make sure it does not drift into web search
