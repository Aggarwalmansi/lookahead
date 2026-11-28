# `lookahead.ui` — command line, live view, report

**Purpose.** User-facing entry points (PRD Section 14).

**Public API.**

- `cli.app` (Typer) and `cli.main()` are the `lookahead` console script.
  Commands so far:
  - `version`
  - `ltf validate|schema|compact`
  - `ingest claude-code|nebius|open-swe`
  - `hooks install|uninstall|status`
  - `splits make|check`
  - `profile`
  - `report`
  - `cache audit`
- `cli.parse_since("7d")` and `cli.encode_project(path)` are helpers.
- `html_report.render_html(report) -> str` and
  `write_report(report, path)` produce the single-file report. Its template
  is `templates/report.html.j2`.
- `svg.stacked_bar`, `svg.session_bars`, `svg.cdf`, `svg.cdf_multi`,
  `svg.lines` and `svg.heatmap` are small SVG charts with no plotting
  dependency. `svg.standalone()` embeds CSS for standalone figure files.

**Invariants.**

- Read-only commands never change user setup. Commands that do
  (`hooks install`) back up first and have a tested undo.
- The HTML report is self-contained: no `<script>`, no `<link>`, no
  external URL. All trace strings are escaped.
- Heavy imports happen inside commands, not at module import.
