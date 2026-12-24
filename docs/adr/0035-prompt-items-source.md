# 0035. Propose items named in the user's prompt (benchmark only)

- Status: accepted for the benchmark; not in the gateway
- Date: 2026-12-24

## Context

The shipped predictor was trained on sessions without remote calls, and it can only
repeat a call the session already made, or read a file it saw. It cannot propose "the
next issue on the list". The safety rules allow a remote read only if its arguments come
from trusted text, and the user's prompt is trusted text
(`docs/REMOTE_EXPERIMENT_DESIGN.md`).

## Options

1. Retrain the predictor on remote calls. No open trace has them.
2. Let a language model propose calls. Slow, and its input would include tool output.
3. Copy the agent's own last call and swap in the prompt's other items of the same shape.

## Decision

Option 3, `lookahead.engine.prompt_items.PromptItems`.

- A template comes only from a real call with exactly one argument that is a prompt item.
- Tool output is never read, so text in an output cannot choose or change a proposal.
- Proposals carry no provenance label, and the policy's content check still decides. An
  argument copied from the agent's call that is not trusted text is refused.
- The effect lattice, the taint rule and the shipped allowlist are unchanged.

## Consequences

- It works only when the prompt names the items. Items found on the way stay refused.
- MCP does not show a server the user's prompt. To use this in the gateway, a client would
  have to pass the prompt on. That is a new trusted input and needs its own decision.
- Numbers in a prompt that are not items ("at most 4 files") cost wasted calls.
