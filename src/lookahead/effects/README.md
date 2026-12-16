# `lookahead.effects`: tool effect model and speculation safety

**Purpose.** This module implements PRD Section 7. It decides whether a
predicted tool call may be speculated at all, and what the engine must
check before serving its result. The design is in ADRs 0003, 0005 and 0018.

## Public API

| Module | API |
| --- | --- |
| `lattice` | `ORDER`, `join(*e)`, `leq(a, b)`, `rank`, `speculable`, `RULES[e].requirement` (`Requirement.READ_SET` / `SANDBOX` / `UNTAINTED_ALLOWLISTED` / `NEVER`), `parse_effect("E0")` |
| `shell` | `classify_shell(cmd) -> ShellVerdict(effect, reason, commands, globbed)`, `classify_argv(argv)`, `lex`, `SPECULATIVE_ENV`, `READ_ONLY_COMMANDS`, `TEST_RUNNERS`, `GLOB_SAFE` |
| `registry` | `load_registry() -> Registry` (`entries()`, `agent_tool`, `server_for(package)`), loaded from `registry.yaml` |
| `annotations` | `hint_floor(ann, base)` (raise-only), `trusted_class(ann)` (spec defaults, for trusted servers) |
| `classify` | `Classifier(config, registry)`, with `.builtin(agent, tool, args)`, `.mcp(ServerRef(name, package), tool, args, annotations)` and `.claude_code(tool_raw, args)`; each returns a `Classification(effect, source, reason, key, hosts, shell)` |
| `taint` | `TaintTracker` (`add_trusted(origin, text)`, `origin_of(value)`, `label(args, sources) -> Label`), `Origin`, `is_secret_path`, `secret_in(words, globs)`, `urls_in`, `looks_like_url` |
| `config` | `EffectsConfig` (mode, allow_hosts, trust_annotations, servers, overrides, budgets), `load_config(global, project_dir)`, `Mode` |
| `policy` | `Policy(config, tracker, meter).decide(classification, args, sources) -> Decision(speculate, serve, effect, requirement, reason)`, `BudgetMeter(budgets, clock)` |

**CLI.**
- `lookahead doctor [--tools] [--json]` shows the effective config, every
  override, and the class of every registry tool.
- `lookahead effects shell "<cmd>"` classifies one command without running
  it.

**Script.** `make effects` writes the class coverage of the real traces to
`docs/effects/coverage.md`.

## Invariants

- **Unknown is never speculated.** A tool that is not in the registry
  (matched by package identity for MCP servers), a shell command outside
  the allowlist, or a malformed annotation all give `UNKNOWN`.
- **Evidence only raises.** Registry, annotation and shell evidence are
  combined with `join`, so they can only raise a class. User overrides are
  the only way to lower one, and `doctor` shows them all.
- **The shell boundary is fuzzed.** No write-capable command is ever `E0`
  or `E1`. This is tested two ways:
  - a grammar of dangerous constructs;
  - running every `E0`-classified generated command under bash and zsh,
    then checking the file tree is byte-identical.
- **E2 needs both.** Untainted arguments, and every host on the allowlist.
  The allowlist is empty by default, and `E3` is never speculated.
- **Untainted means user-written.** A leaf is trusted only as a whole token
  span of trusted text; a URL-shaped leaf only if it equals a whole URL of
  trusted text (ADR 0031). Fragments of a user's URL are tainted.
- **No secret reads.** Secret paths (`.env*`, `*.pem`, `id_*`,
  `*credentials*`, `.ssh/`, `.aws/`) are never read speculatively.
- **No speculation leaves the machine** except `E2` to an allowlisted host.
  Nothing in this module does I/O beyond reading config and
  `registry.yaml`.
- **The engine must set `SPECULATIVE_ENV`.** Speculative shell runs use it;
  without `GIT_OPTIONAL_LOCKS=0`, `git status` rewrites `.git/index`.
