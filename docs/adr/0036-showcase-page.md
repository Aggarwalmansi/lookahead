# 0036. A static showcase page that runs the real safety code

- Status: accepted (the owner approved building the page on 2026-12-24)
- Date: 2026-12-24

## Context

A visitor could not see Lookahead work without installing it. Hosting Lookahead as a
service would mean uploading people's code, which breaks its privacy promise, and a
server costs money.

## Options

1. A hosted demo on a server.
2. A page with recorded answers only.
3. A page that rewrites the safety rules in JavaScript.
4. A static page that runs the Python safety code in the browser with Pyodide.

## Decision

Option 4. `scripts/mkdocs_hooks.py` packs `lookahead/ltf` and `lookahead/effects` from
`src/` at build time, so the page cannot drift from the code. `docs/showcase/checker.py`
builds the inputs and calls the production classifier and policy.

- Pyodide (MPL-2.0) is loaded from the jsDelivr CDN, at a pinned version, only when the
  visitor asks for a check. The installed product is unchanged and makes no such request.
- What the visitor types stays in a web worker. Nothing is executed: the code only
  classifies text.
- The page's own security policy allows scripts and connections from its own site only.
  The worker fetches the CDN files under its own rules.
- Numbers come from the registry, like every other page.

## Consequences

- The first check downloads several megabytes. The rest of the page does not need it.
- If the CDN is down, the checker says so and the rest of the page still works.
- The web-address check assumes the prompt is trusted text, which the released gateway
  does not have yet (ADR 0035). The page says so.
