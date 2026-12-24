# ADR 0018: Classification sources, the shell classifier and the registry

- Status: accepted
- Date: 2026-11-29
- PRD: Sections 7.2, 16.1 (fuzz), 19.1 ("shell classifier misses a write path")

## Context

PRD 7.2 lists four sources of a tool's class:
- a static registry;
- MCP annotations;
- a shell classifier;
- user overrides.

The shell classifier is a security boundary: an `E0` verdict on any
write-capable command blocks a release. The PRD suggests `shlex`, then
`bashlex`. But `bashlex` is GPL-3.0, which the licence rule (CLAUDE.md
rule 4) does not allow.

## Options

**Shell parsing.**
1. `shlex` alone. It does not separate newlines from spaces, nor see
   `$(...)`, backquotes or process substitution as structure.
2. A full POSIX grammar (`bashlex`, or a port of it). That brings the
   licence problem, and bash, zsh and sh still differ.
3. A small rejecting lexer that refuses every construct whose meaning
   could differ between shells, then checks per-command flags.

**MCP identity.** Match a registry server by the user's name for it, or by
its package identity.

## Decision

**Shell: option 3** (`effects/shell.py`).

*Rejected before any token is examined:*
- redirection, here-documents, background `&`, `|&`, `;;` and `;&`;
- every `$`, and backquotes and backslashes outside single quotes;
- parentheses and braces;
- an unquoted `#`, and `!` other than as a whole word;
- any control character anywhere, including newline and CR;
- any non-ASCII character outside quotes;
- environment assignments and path-qualified commands.

*The allowlist and its flags:*
- The allowlist is exactly the PRD's: `ls cat head tail wc rg grep find
  git{status,diff,log,show,branch --list} pwd which`.
- Each command has an explicit flag allowlist:
  - `tail -f` is excluded because it blocks;
  - `rg --pre` and `-z` because they run programs;
  - `find -exec`, `-delete` and `-fprint*` because they run or write;
  - `git --output`, `--ext-diff` and `-c` because they write or run.
- A flag is treated as consuming the next word only when the tool
  certainly does. For example, git's optional-value flags take only
  `--x=v`. So the classifier never skips a word the tool would read as an
  option. GNU and git option abbreviations (`--outp`) are refused because
  names must match exactly.

*Globs:*
- Unquoted globs are allowed only for `ls cat head wc grep`. These have no
  write-capable or exec-capable flag at all, so a file named `-delete` or
  `--pre=sh` cannot turn a glob into a write.

*Test runners (`E1`):*
- `pytest`, `python -m pytest`, `uv run pytest`, `npm test`, `go test`,
  `cargo test`, `tox`, `make test`.
- An argument that points outside the sandbox (absolute, `~` or `..`) is
  refused.

*Runtime environment:*
- Speculative runs must use `SPECULATIVE_ENV` (pagers off, external diff
  off, `GIT_OPTIONAL_LOCKS=0`). Measured on day 8: plain `git status`
  rewrites `.git/index` when files are stat-dirty, so git reads are `E0`
  only with optional locks off. A test pins this.
- The engine (day 9) must run commands with a non-interactive `sh -c`, a
  fixed system `PATH` and no rc files. The classifier's guarantee assumes
  that, not the user's aliases or functions.

**Registry: verified names only** (`effects/registry.yaml`, checked
2026-11-29 against the linked sources):
- Claude Code (tools reference), plus legacy names seen in the owner's
  recorded sessions;
- Codex (`exec_command`, whose `cmd` is a string);
- Cline (ClineCore names);
- the MCP filesystem, git and fetch reference servers;
- the GitHub MCP server's read and write tools that the README shows.

Cursor documents only display names, so no Cursor tool is registered.
Reads that could not be confirmed verbatim are left out (`UNKNOWN`). A
`tests/unit/test_effects_registry.py` table checks every entry.

**MCP: match by package identity.** The identity comes from the gateway's
upstream command, or the user's `effects.servers` map. A server merely
named `filesystem` gets no registry class.

**Annotations** (`effects/annotations.py`, MCP schema 2025-11-25):
- Hints that are present can only raise a class, and missing hints are
  "no information".
- `openWorldHint: true` raises to `E3`, except for a tool the registry
  already knows as an `E2` read of its own API host.
- For servers in `effects.trust_annotations`, the class comes from the
  annotations with the spec defaults:
  - read-only and closed-world gives `E0`;
  - read-only and open-world gives `E3`, which is the PRD's example;
  - otherwise `E4` or `E5`.

**Overrides** are final and can loosen a class. They are keyed
`agent:tool` or `mcp:<server name>:<tool|*>`, and `lookahead doctor`
lists them.

## Consequences

**Tests.**
- The fuzz test (`tests/property/test_shell_fuzz.py`) has two oracles:
  - a grammar of dangerous constructs and write commands that must never
    be `E0` or `E1`;
  - actually running every `E0`-classified generated command under bash
    and zsh in a throwaway git repo with flag-named files, then requiring
    a byte-identical tree.
- A self-test checks that the execution oracle catches forced writes.

**Coverage and cost.** On real traces, 14–20% of public-dataset shell
commands are `E0` today (`docs/effects/coverage.md`). The biggest misses
are a leading `cd DIR &&` and `2>&1` / `2>/dev/null`. Both are outside the
PRD's allowlist rule, and relaxing either is a decision for the owner: the
coverage report gives what-if numbers. `classify_shell` takes about 15 µs
at the median on real commands.

**Update (2026-12-24).** The owner approved narrow forms of both, and
`python -m unittest`: see ADR 0033, which also refuses `git -C`.

**Not covered.** PowerShell is `UNKNOWN`, and so is any non-default shell
in Codex's `shell` argument.
