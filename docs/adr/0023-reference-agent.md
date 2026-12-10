# ADR 0023: Reference agent: a port of mini-swe-agent, bash through the engine

- Status: accepted
- Date: 2026-12-08
- PRD: Sections 13.1, 5.4

## Context

PRD 13.1 asks for a small agent based on mini-swe-agent. Its actions must
go through the Lookahead engine, and it must emit LTF with exact timing and
prompt segments. mini-swe-agent 2.4.6 is MIT-licensed (verified on PyPI on
2026-12-08). The package depends on litellm, datasets, textual, jinja2 and
pydantic, among others.

## Options

1. **Depend on the package** and plug in our own model and environment
   classes. This brings in litellm's large tree and its own model-calling
   paths, which we would have to keep out of the way.
2. **Port the loop.** The agent is about 200 lines: system and instance
   prompts, one fenced bash action per response, format-error handling,
   and a submit sentinel. Copy the loop and prompts with the MIT notice.
3. Write a new agent. That would lose the "minimal, known agent" property.

## Decision

Option 2 (chosen by the owner on day 12): `src/lookahead/agent/`, with
`NOTICE.md`.

- **Actions.** Each bash action is the built-in call
  `lookahead/run_command(command)`.
  - The registry gives it effect E0 with `shell_arg: command`, so its
    class is the shell classifier's verdict: E0, E1, E4 or UNKNOWN. Only
    E0 and E1 commands are ever speculated.
  - It is not served by the gateway (not in `BUILTIN_TOOLS`).
  - The result carries `rc=<exit code>` on its first line, so the exit
    code is part of the equivalence.
- **Speculation.** E0 commands run in place and are stamped by a tree
  snapshot. E1 commands run in the sandbox and are stamped by the content
  root.
  - A command naming the repo by absolute path is never speculated; it
    could reach outside the sandbox.
- **Environments.**
  - `DirectEnv` runs commands with no engine. It is used for recording and
    for the `off` configuration.
  - `EngineEnv` sends every command through the engine's `Runner`.
  - Both use the same environment variables: mini-swe-agent's pager
    settings, and no pytest cache or bytecode.
- **Predictor.** The day-7 bundle, with agent id `mini-swe-agent` (in the
  bundle's agent table). Its concrete candidates are repeats of earlier
  commands, which covers the edit → test loop. An oracle source,
  proposing the recording's own next command, gives the upper bound.

## Consequences

- No new runtime dependencies (`httpx` is already present through `mcp`).
- The shell classifier is deliberately conservative. Commands
  mini-swe-agent's own prompt suggests, such as `nl -ba f | sed -n '1,20p'`,
  `python script.py` and `cd dir && …`, are UNKNOWN. They are never
  speculated, and they flush the buffer. Live hit rates are measured under
  this conservatism, not tuned around it.
- The workspace must be the only entry of its parent directory. Otherwise
  `ls -la` would show `..` changing because of files outside the task.
- **Confinement.** Commands are model-chosen and run on the host, so
  under the benchmark they run confined (ADR 0026, added on day 12 after
  an unconfined run left its task folder).
- **First action only (day 13).** Small local models plan a whole task in
  one reply, about ten fenced actions at once. Upstream answers that with a
  format error, so after three such replies the run ends with nothing done.
  This happened in 3 of the first 4 day-13 recordings.
  - With `AgentConfig.first_action_only` (`record --first-action-only`),
    each reply is cut right after its first complete action block before it
    is parsed and added to the history, as a stop sequence would cut it.
  - The flag is stored in the recording's meta, and replays apply the same
    cut. Prompts and hashes are therefore identical across configurations.
  - This departs from upstream, which keeps the whole reply. It is off by
    default, and the day-12 hosted recordings did not use it.
