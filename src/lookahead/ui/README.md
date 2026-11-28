# `lookahead.ui` — command line, live view, report

**Purpose.** User-facing entry points (PRD Section 14).

**Public API.** `cli.app` (Typer), `cli.main()` — the `lookahead` console
script. Day 1 commands: `version`, `ltf validate`, `ltf schema`.

**Invariants.** Read-only commands never change user setup; commands that do
(from day 2: `hooks install`) back up first and have a tested undo. Heavy
imports happen inside commands, not at module import.
