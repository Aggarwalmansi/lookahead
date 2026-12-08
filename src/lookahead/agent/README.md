# `lookahead.agent`: the reference agent

**Purpose.** PRD 13.1–13.3. A small agent we fully control (a port of
mini-swe-agent's loop; MIT, see `NOTICE.md`). It writes LTF natively, with
exact timing and prompt segments. Its LLM calls are recorded once and then
replayed under every configuration. Design: ADRs 0009, 0023 and 0024.

## Public API

| Module | API |
| --- | --- |
| `loop` | `Agent(model, env, repo_root=, task_id=, repo_id=, config=AgentConfig(step_limit, ...))`; `await run(task) -> AgentResult(exit_status, submission, prompt_hashes, session, outcomes)` |
| `env` | `DirectEnv(repo)`; `engine_env(repo, mode, source, gate=)` (async context manager yielding `EngineEnv`); `agent_env`; `command_call` |
| `llm` | `load_providers`, `load_dotenv`, `OpenAICompatClient(providers, limiter, env=)`, `RateLimiter(db)`, `Completion`, `ModelLimits`; errors `LLMError`, `RetryableError`, `DailyCapReached` |
| `fallback` | `FallbackChain(client, [Target(provider, model), ...])`, `Target.parse("provider:model")` |
| `record_replay` | `Recording` (`save`, `load`, `actions`), `RecordingModel`, `ReplayModel`, `request_hash`; errors `ReplayMismatch`, `ModelSwitched`, `ReplayExhausted` |
| `confine` | `Confinement.for_repo(repo, home, tmp)` with `wrap(command, cwd)` and `env()`; `available()`; `profile(read_write, read_only)` |
| `oracle` | `RecordingOracle(actions)`: a candidate source that proposes the recording's next command |
| `prompts` | the templates, `parse_actions`, `observation`, `normalise_output`, `is_submission` |

## Invariants

- **One action per step.** A response with zero or several fenced actions
  gets a format-error message. After 3 such responses in a row, the run
  ends.
- **Observations are deterministic.** Durations, seeds, sandbox roots and
  `ls -l` times and repr addresses are masked, and confined Python seeds
  `random` at start-up. With equal files, two runs of a command give equal
  prompts.
- **Every command is `run_command`.** Its class is the shell classifier's
  verdict, so only E0 and E1 commands can be speculated.
- **The replay guard.** A replayed prompt whose hash differs from the
  recorded one raises `ReplayMismatch`, and the run fails.
- **Confined.** Under `lookahead.bench.run`, every command (real or
  speculative) runs under `sandbox-exec`. It cannot read outside its task,
  its own `HOME`/`TMPDIR` and its Python installation. It cannot write
  outside its task and its own `HOME`/`TMPDIR`. It has no network
  (ADR 0026).
- **Free-only providers.** A provider marked `free_only` (OpenRouter)
  sends only model ids that end in `:free`.
- **Bench-only egress.** Only `llm.OpenAICompatClient` opens connections,
  and only when `lookahead.bench.run record` uses it.
- **Privacy.** Recordings keep request hashes and responses, never
  prompts. LTF keeps hashes, sizes and features, never contents. Keys are
  never logged.
