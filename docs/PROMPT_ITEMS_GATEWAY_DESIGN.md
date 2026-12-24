# Design: letting the gateway fetch items the user names

Status: **proposed, 2026-12-24. Nothing here is built.** It adds a new trusted
input, so it needs the owner's approval first.

## Goal

The remote-tool experiment (`docs/bench/remote.md`) passed only with a source that
reads the user's prompt. The gateway cannot see the prompt: MCP does not send it to a
server. This design gives the gateway the items the user names, without letting
anyone else name them.

## What Claude Code offers

Checked in its [hooks reference](https://code.claude.com/docs/en/hooks) on 2026-12-24.

- **`UserPromptSubmit` is not safe to trust.** It carries the prompt, but it also fires
  for text the user did not type: scheduled tasks, a background subagent's report, a
  message from another session. A subagent's report can repeat an attacker's web page.
  The documented input has no field that tells these cases apart.
- **`UserPromptExpansion` is narrower.** It runs "when a user-typed command expands into a
  prompt", and gives `command_name`, `command_args` and `command_source`. The expansion
  hook does not run when the model calls a skill itself.
- **Pasted text** can be marked with `<pasted_content>` lines, but the documentation says
  some pastes arrive unmarked.
- **Session identity.** Hooks get a `session_id`. No session id is documented for a stdio
  MCP server; it gets `CLAUDE_PROJECT_DIR`.

## Options

| Option | For | Against |
| --- | --- | --- |
| A. Trust every `UserPromptSubmit` | No effort for the user | Attacker text can become trusted. **Rejected** |
| B. A typed command, `/ahead fix issues 12, 15 and 18` | Only typed text counts | The user must type `/ahead` |
| C. An MCP tool the agent calls with the prompt | Works in any client | The model could pass on injected text. **Rejected** |

**Recommendation: B.** It is the only one of the three where the documentation supports
the claim "the user typed this".

## How it would work

1. `lookahead hooks install --ahead` adds a small `/ahead` command that passes its
   arguments on as the task, with `disable-model-invocation: true`, and a
   `UserPromptExpansion` hook for that command only. Uninstall is byte-exact, as today.
2. The hook checks that the event is a slash command, the name is exactly ours and the
   source is the one we installed. If the text contains pasted content, it sends nothing.
3. It extracts **items only**: numbers, whole URLs and file paths. Other words are
   dropped, so they never become trusted.
4. It sends the items over a Unix socket in a folder only the user can open. **Nothing is
   written to disk**, as the privacy rule requires.
5. The gateway keeps the items in memory for one task: a new `/ahead` replaces them, and
   they expire after 30 minutes.
6. `PromptItems` proposes from them. The existing policy still decides: allowlisted host,
   E2 class, budgets, untainted arguments.

## What changes in the safety rules

- **No change** to the effect classes, the whole-URL rule or the empty default allowlist.
- **New:** a second source of trusted text in production. Until now production registers
  none, so in practice no network read with arguments runs early.
- **Off by default**, and it starts in shadow mode like everything else.

## Risks

| Risk | Answer |
| --- | --- |
| The user pastes attacker text after `/ahead` | Marked pastes are refused. Unmarked ones are not detected, which is why only items count, and only on allowlisted hosts. This is the main residual risk |
| An attacker picks *which* named item is fetched | Already bounded in `docs/security/non_leak.md`; fewer trusted values make the bound smaller |
| Two sessions in one project | The gateway cannot tell them apart. If two gateways serve the project, the feature turns itself off |
| Another program run by the user writes to the socket | It could already make the request itself. Out of scope, stated |
| A wrong guess costs the server a request | Budgets apply, and wasted calls are reported |
| A remote result is up to 30 s old | Existing E2 rule. The host must be allowlisted by the user |

## Tests

1. Every non-typed route (subagent report, scheduled task, message, model-invoked skill,
   pasted block) yields **no** trusted item.
2. The generated URL attacks, sent through the real hook and gateway: no leaks.
3. Two sessions in one project: the feature is off.
4. Install and uninstall restore the settings byte for byte.
5. Shadow mode on a real read-only server before any result is served.

## Pass mark, fixed now

The hook, the socket and the gateway replace the direct call used in the benchmark. The
primary case of `docs/bench/remote.md` is rerun through them:

- lower end of the 95% interval at least 1.05x;
- 0 wrong results and 0 leaks;
- the hook adds at most 30 ms per `/ahead` command at p95 (the existing hook budget).

If any part fails, the feature is not shipped and the result is published.

## Not known yet

- Whether the installed Claude Code version behaves as documented. The first step is a
  one-hour check that prints which events fire for each route.
- What `command_source` contains for a project command. The documentation shows only the
  plugin example.
- How often people name slow remote items. Nothing measured so far says.
