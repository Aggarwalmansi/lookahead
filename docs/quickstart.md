# Quickstart

<!-- spec-numbers: 60 -->

## Install

```bash
pipx install lookahead-agent        # or: uv tool install lookahead-agent
lookahead version
lookahead doctor                    # checks Python, ripgrep, git, config; changes nothing
```

Python 3.11 or newer, macOS or Linux. Nothing else is required for the
profiler.

## First report (read-only)

```bash
lookahead profile                   # reads ~/.claude/projects, writes ~/.lookahead/report.html
lookahead report --open             # reopen the last report
lookahead cache audit               # prompt-cache breaks, tokens and money lost
```

The target is a first report in under 60 seconds; CI times it on fixture
logs. The report is one offline HTML file: no scripts, no network.

## Exact timing (optional, reversible)

Claude Code logs give approximate timing (permission prompts sit inside tool
time). For exact timing, install the hooks recorder:

```bash
lookahead hooks install --dry-run   # show the diff to your settings
lookahead hooks install             # backs up the settings first
lookahead hooks status
lookahead hooks uninstall           # restores the settings byte for byte
```

## Speculation through the gateway (opt-in, reversible)

```bash
cd your-project
lookahead gateway wrap --dry-run    # show the change to the project's MCP config
lookahead gateway wrap              # route its stdio MCP servers through Lookahead
lookahead top                       # live view of the session
lookahead gateway status
lookahead gateway unwrap            # restore the MCP config byte for byte
```

The gateway starts in **shadow mode**: it speculates and compares, but never
serves a speculative result. After a session with zero shadow mismatches you
may switch on serving:

```bash
lookahead mode on                   # refused while shadow mode has seen a mismatch
lookahead mode off                  # record only
```

The installed package has no trained predictor, so on its own it guesses nothing: it
only checks whether a repeated read could have been reused. Guessing needs a
predictor file you train yourself (`--bundle`).

## Undo everything

`lookahead gateway unwrap`, `lookahead hooks uninstall`, then
`pipx uninstall lookahead-agent`. Lookahead keeps its own files in
`~/.lookahead/`; delete that directory to remove its reports and traces.
