# Corrections and clarifications to the PRD

Each entry: what the PRD says, what was found, what the code does, date.

## 2026-11-28 (day 1)

1. **Truncated table cells in Section 4.** The `prompt_segments` and `spec`
   rows of the LLMCall/ToolCall tables are cut off at a `|` inside a code span
   (`{kind: system |` and `{outcome: hit |`). Reconstructed as:
   `PromptSegment{kind ∈ system|tools|history|user|assistant|tool_result|other,
   sha256, tokens_est, bytes}` and `SpecInfo{outcome ∈
   hit|partial|miss|squash|not_eligible, predicted_p, saved_s, wasted_cpu_s,
   squash_reason}` (outcomes taken from the badges in Section 14.4).
2. **External paths.** The PRD says absolute paths outside the repo become
   "`<external>/basename` hashes". Hashing only the basename would give two
   different files (`/etc/passwd`, `/var/passwd`) the same `args_key`, which
   breaks "args_key equality = same call". Code uses
   `<external>/<sha256(full normalised path)[:16]>`.
3. **Volatile fields.** The PRD says drop "known-volatile fields (request ids,
   timestamps)". Dropping a field that changes the result would merge two
   different calls into one key (a stale-hit risk). Code drops only clearly
   meta fields globally (`request_id`, `trace_id`, `span_id`, `nonce`,
   `idempotency_key`, `_meta`) and label-only fields per tool (Claude Code
   `Bash`/`Task`/`Agent` `description`). Generic `timestamp` fields are kept.
4. **Shell whitespace normalisation.** "Tokenise with shlex" and re-join loses
   quoting (`echo $HOME` vs `echo '$HOME'` would collide). Code uses a
   quote-aware scanner that collapses only unquoted whitespace (newlines kept as
   separators; here-documents untouched). `shlex` tokenisation is used for
   vocabulary classification (test runner detection, targets), not for the key.

## 2026-11-28 (day 2)

5. **LLM timing source.** The PRD estimates LLM time as timestamp(assistant)
   − timestamp(previous user/tool_result). Current logs (Claude Code 2.1.3xx)
   also hold `api-request` records, linked from each response by
   `requestRef`, whose timestamp is when the request was sent. The ingester
   uses that as `t_request` when present and falls back to the PRD rule
   otherwise.
6. **Split assistant messages.** One API response is written as several
   `assistant` records (one per content block) that repeat the same `usage`.
   Counting usage per record would over-count by 2–6×; the ingester counts it
   once per `message.id` (checked: usage identical across all 970 split
   groups in the 5 local logs).
7. **Hook events.** All PRD 5.2 event names exist. `PermissionRequest` has
   no `tool_use_id`, so the merger matches it by tool name + input hash.
   `PermissionDenied`, `SubagentStart` and `SubagentStop` are also recorded.
   `PreToolUse` fires before the permission prompt (ADR 0012).
8. **`--project` scope** writes `.claude/settings.local.json`, not the
   shared `.claude/settings.json` (the hook command holds local paths).
9. **Subagent transcripts** live in
   `<session-id>/subagents/agent-<agent-id>.jsonl` (not inline sidechains);
   they carry the parent's `sessionId` plus `agentId`. The parent's
   `Agent` tool result holds `toolUseResult.agentId`, used to link
   `parent_call_id`.

## 2026-11-29 (day 3)

10. **Open-SWE-Traces composition.** The PRD describes 207,489 trajectories
    from SWE-agent and OpenHands with a licence to verify. The dataset card
    at revision `4fa4c2ae9afc6b397bc50391d43450c79993c138` states
    CC-BY-4.0, says v1.0 was cleaned (git-hacking trajectories removed),
    and adds configs v1.1–v2.0 with three more scaffolds (Claude Code,
    OpenCode, mini-swe-agent) and more teacher models. With the owner's
    agreement the 20,000-row sample is stratified over all five scaffolds
    (ADR 0013). nebius/SWE-agent-trajectories is CC-BY-4.0 as the PRD says.
11. **Sampling method.** The PRD suggests `datasets` streaming. Uniform
    sampling by streaming still reads most of each file, so the downloader
    reads chosen Parquet row groups and only the needed columns over HTTP
    range requests (`huggingface_hub` + `pyarrow`), pinned to a commit sha
    (ADR 0013). `datasets` is not a dependency.
12. **Privacy fix to day-2 canonicalisation.** `args_canonical` kept the
    text of edit/write arguments (`old_string`, `new_string`, `content`, …),
    which are file contents, contrary to ADR 0002. These fields
    (`CONTENT_FIELDS` in `ltf/canonical.py`) are now stored as
    `{"sha256", "bytes"}`. Equality classes are unchanged (same text, same
    digest), but `args_key` values of such calls differ from day-2 output,
    so day-2 LTF files must be re-ingested. The committed fixtures are raw
    redacted logs, not LTF, so they are unaffected.
13. **No `tool_call_id` in Open-SWE.** `tool` messages carry only `role`,
    `content` (and empty `tool_calls`), so results are matched by position
    after each assistant message; extra and missing results are counted.
14. **No trajectory id in nebius.** The same `instance_id` appears in many
    rows (different models and runs), so session ids use the source file
    and row index at the pinned revision.
15. **PRD open question 4 (per-step status).** Outputs are full text in both
    datasets, so `output_features` are computed for every call. An explicit
    status exists only for OpenHands (`[Command finished with exit code
    N]`), mini-swe-agent (`returncode`) and Claude Code (`<tool_use_error>`);
    SWE-agent (both datasets) and OpenCode have none, recorded as
    `status_source = "none"`.

## 2026-11-29 (day 4)

16. **Amdahl ceiling denominator.** PRD 6.2 defines the hideable fraction f
    without fixing the base. Over wall time, the owner's real sessions
    (95.1% of 122.9 h spent waiting for the user) give a ceiling of 1.00x
    regardless of the tools. The profiler uses **active time** (wall −
    waiting on you) as the base and still reports wall-time shares
    (ADR 0014).
17. **Interactive tools are human time.** `AskUserQuestion` and
    `ExitPlanMode` block on the user; in the real logs one call took
    7,098 s. They are counted as waiting on you, not tool stall, and are
    never hideable (`profile/decompose.py: HUMAN_TOOLS`).
18. **Report charts without matplotlib.** PRD 3/14.3 name matplotlib for
    inline SVG. Its runtime dependency Pillow is licensed MIT-CMU, which is
    not on the Section 0 list, and numpy + matplotlib imports would take
    part of the first-run budget. The report uses small hand-written SVG
    (`ui/svg.py`) instead; output is still one offline file (ADR 0014).
19. **Spend in the day-4 report.** PRD 6.4 lists spend in the headline, but
    prices are verified on day 5 (PRD 11.3). Day 4 shows token counts and
    the cache hit rate; spend reads "not priced" and the pricing version is
    `none`.

## 2026-11-29 (day 5)

20. **Prices verified.** `cachelens/pricing.yaml` holds the Anthropic,
    OpenAI and Google prices exactly as quoted on their official pages on
    2026-11-29 (URLs in the file). The PRD gives no figures to correct.
    Notes for readers:
    - Opus 5.5 and Sonnet 5.5 cache reads are 0.05x input, not the usual
      0.1x.
    - Haiku 5.5 is priced by prompt length (more than 100,000 tokens costs
      more).
    - Gemini 4 Carbon prices double on 2026-12-01.
21. **Claude Code uses the 1-hour cache TTL.** The PRD treats cache writes
    as one number. The owner's logs show 18,078,802 tokens written at
    1 hour against 53,892 at 5 minutes. LTF gains the optional
    `LLMCall.cache_write_1h_tokens`, filled from
    `usage.cache_creation.ephemeral_1h_input_tokens`. This is a
    backward-compatible schema addition; `docs/ltf/schema.json` is
    regenerated.
22. **No `tiktoken`.** PRD 3 and 11.2 name `tiktoken`, but it downloads
    its vocabulary over the network on first use (Section 0 rule 7). Token
    counts for prefix blocks use a local regex split, labelled an estimate
    (ADR 0015).
23. **Redactor keeps the cache TTL split.** `ingest/redact.py` now keeps the
    two integer fields of `usage.cache_creation`. The 3 real fixtures were
    re-redacted from the same source logs. Records, timestamps and
    structure are unchanged; only the random keyed stand-ins differ (a new
    key each run). The leak test still passes.
24. **Study scope on day 5.** F1–F3 and F6 use the owner's Claude Code
    sessions only, which have approximate timing; there are no exact-timing
    sessions yet. F3's simulated ceilings for the datasets need the day-11
    latency models. Figures are hand-written SVG (CORRECTIONS 18). F4
    reports plug-in entropy, which is biased low for sparse contexts; the
    Miller-Madow values are in `docs/study/study.json`.

## 2026-11-29 (day 6)

25. **Predictor inputs that cannot exist offline.** Some PRD 8.2 and 8.3
    inputs need information a causal model or a content-free trace cannot
    have:
    - "Fraction of session elapsed" needs the session's end time, which a
      causal model does not have, so it is dropped.
    - Two candidate sources need path text, which LTF stores only as
      hashes: `list_dir` parents of mentioned paths, and files imported by
      the last-read file. They are left for the runtime.
    - The ranker cannot use path depth or extension, for the same reason.

    Prediction points are the first event of each step (ADR 0016).
26. **LightGBM packaging.** `lightgbm` and `numpy` are an optional extra,
    `lookahead-agent[predict]`, and are in the dev group, so the profiler
    install stays small. LightGBM's macOS wheel links Homebrew's `libomp`,
    so CI runs `brew install libomp` on macOS. numpy's licence expression
    includes bundled Zlib and CC0 parts alongside BSD-3-Clause, MIT and
    0BSD. Both are more permissive than MIT, and the PRD's own stack
    (LightGBM, scikit-learn) requires numpy, so it is accepted.
27. **M2 hyperparameters chosen on validation repos.** The first M2 (learning
    rate 0.1, 63 leaves, 50 rows per leaf) stopped improving on validation
    after 20 rounds, at multi-log-loss 1.243. Of four settings tried, the
    validation-best was learning rate 0.05, 31 leaves, 200 rows per leaf
    and L2 regularisation 10: 534 rounds, log-loss 1.110, top-1 0.599
    against 0.589. But its 534 × 22 trees put `predict` at p99 2.09 ms,
    over the 2 ms budget, and latency is a hard requirement. The shipped
    setting is the best one under that budget: learning rate 0.05, 63
    leaves, 200 rows per leaf, `cat_smooth` 50, `max_cat_to_onehot` 32.
    It ran 146 rounds on validation, with log-loss 1.116 and top-1 0.598.
    Test repos were not used to choose. A categorical-code
    bug (`-1` for "no previous call") was fixed at the same time. The run
    log is kept in `data/results/predict_day6.log`.
28. **Exact-call ceiling.** Before reading exact-call accuracy, note how
    often the true call is among the candidates at all (`args_ceiling` in
    P1). On validation repos this is 53.8% for nebius SWE-agent, 8.5% for
    Open-SWE and 2.1% for the owner's Claude Code sessions: only 35 of
    1,059 next calls there repeated an earlier call. Shell-heavy agents
    rarely repeat exact commands, so history-based candidates cap
    exact-call accuracy. This is a negative result to report (PRD 17.4).
    It is also why the engine's edit → test case (`run_tests` repeats) is
    the main opportunity.
29. **Isotonic calibration is keyed by agent and candidate rank.** PRD 8.4
    asks for "isotonic regression on the final candidate probability". A
    single map fitted on every candidate calibrated the list as a whole,
    but not its top. On the synthetic corpus, top-candidate ECE stayed at
    0.22, because at equal raw p the first candidate hits far more often
    than the fourth. The shipped calibrator keeps one isotonic map per
    `agent|rank`, rank in {1, 2, 3+}. Keys with fewer than 2,000
    validation candidates fall back to the per-rank and then the pooled
    map. Each value is capped at the rank above it, so the order never
    changes. It is still isotonic regression on the final probability,
    with a context key (ADR 0017).
30. **M3 GRU in NumPy, and its ship rule.** The PRD suggests CPU or Kaggle
    training. M3 is written in NumPy, with BPTT checked by finite
    differences, so it adds no framework dependency, and it trains in
    38 s on the M-series CPU. The PRD's "must beat M2 to ship" was fixed
    before results were read as: name top-1 above M2 with non-overlapping
    repo-bootstrap CIs. It does not: 0.551 [0.537, 0.564] against
    0.565 [0.551, 0.578]. So M3 stays in the bundle for comparison and
    MIX ships.
31. **ECE confidence intervals reuse the full-sample bins.** Each item
    keeps the equal-mass bin it has in the full sample, and a repo
    resample re-weights the per-repo bin sums. The point estimate is exact.
    Re-binning every resample would cost about 100 s per model and slice
    over a million candidates, and would make the CI slightly wider.
32. **LLM drafter: a local 1B model and a second prompt.**
    - The model is `gemma3:1b` via a local Ollama, not an 8B model on a
      free hosted tier. That keeps the run free of network egress and
      keys; the owner chose it on day 7.
    - The first prompt numbered the history lines. Only 104 of the 500
      replies contained a valid tool name, giving name top-1 0.030
      [0.015, 0.047] (`data/results/llm_drafter_prompt_v1.json`). In 6
      replies inspected by hand, 3 were lists of line numbers
      (`{"next": [2, 6, 8]}`).
    - Prompt v2 uses bullets and says "use action names exactly as
      listed". That fixes the format, not the model's judgement. It is the
      only prompt change, it was made before seeing v2's results, and both
      versions are reported.
33. **Transfer matrix scope.** Rows are M2 plus the argument ranker,
    trained per source; per-source M1/MIX rows are not included. Columns
    use at most 400 seeded test sessions per source to bound run time. The
    owner's column covers all 7 of their sessions, from 4 repos, so its CIs
    are wide. Open-SWE's Claude Code, mini-swe-agent and OpenCode traces
    are test-only columns: the scaffold split trains on no single one of
    them.
34. **`bashlex` is GPL-3.0.** PRD 7.2 suggests `shlex` then `bashlex`.
    `bashlex` is GPL-3.0-or-later, which the licence rule does not allow.
    The shell classifier uses its own small rejecting lexer instead: it
    refuses every construct it does not interpret (ADR 0018). It parses
    less than `bashlex` would, which is the safe direction.
35. **MCP annotation names and defaults checked.** Checked against MCP
    schema 2025-11-25.
    - The PRD's four hint names are correct: `readOnlyHint`,
      `destructiveHint`, `idempotentHint`, `openWorldHint`.
    - Defaults: readOnly false, destructive true, idempotent false,
      openWorld true. The destructive and idempotent hints are meaningful
      only when the tool is not read-only.
    - The spec says clients must treat annotations as untrusted unless the
      server is trusted. That is why annotations only raise a class, and
      count fully only for servers the user lists.
36. **Registry tool names differ from common assumptions.**
    - **Codex** has no `shell` tool in current source. Its shell tool is
      `exec_command`, and the command is the string argument `cmd`, not an
      argv list.
    - **Cline**'s current built-in names are ClineCore names (`read_files`,
      `run_commands`, `apply_patch`, ...). The older XML-style names are
      legacy.
    - **Cursor**'s docs give only display names, so no Cursor tool is
      registered, and all of them are `UNKNOWN`.
    - **GitHub MCP** has consolidated its tools: `get_issue`,
      `create_issue` and `update_issue` are now `issue_read` and
      `issue_write`, each with a `method` argument.
    - **Claude Code**'s tools reference no longer lists `LS`, `MultiEdit`
      or `NotebookRead`. They stay registered as legacy names because the
      owner's recorded sessions use them.
    - Only names seen verbatim in the linked sources are registered.
37. **`git status` is not read-only by default.** PRD 7.1 lists `git status`
    as `E0`. Measured on day 8: when files are stat-dirty, plain
    `git status` rewrites `.git/index`. It is `E0` only with
    `GIT_OPTIONAL_LOCKS=0`, which `effects.shell.SPECULATIVE_ENV` sets.
    The engine must run speculative shell commands with that environment,
    and `tests/property/test_shell_fuzz.py` pins the behaviour.
38. **Stat stamps alone are not enough (racy timestamps).** PRD 7.3 stamps
    each path with `(mtime_ns, size, inode, generation)` and trusts it at
    commit.
    - **The problem.** mtimes are coarse: Linux uses a jiffy-granular
      clock, HFS+ whole seconds. So a same-size rewrite within one tick
      leaves the stamp unchanged.
    - **The evidence.** The day-9 property test serves a stale read when
      the extra rule below is removed.
    - **The fix.** git's racy-clean rule: a stat stamp is used only when
      every stamped mtime is at least G (default 50 ms) older than the
      stamping time, and the engine defers the speculation until then.
      E1 is validated by content, not stat (ADR 0004).
39. **What the "Merkle tree over tracked files" covers.**
    - **E1** is stamped by the content root of exactly the bytes copied to
      the sandbox: the files `git ls-files -co --exclude-standard` lists.
      That is PRD 9.7's "tracked plus untracked-but-unignored", not
      tracked files only.
    - **Tree stamps** for `search_text` and git reads skip `.git/objects`
      and the directories git ignores. `rg` and git never read them.
      Walking `.venv` would cost 400 ms per stamp on this repo, against
      12 ms without it.
40. **A symlinked venv or `node_modules` is stamped by listings.** The
    sandbox symlinks these directories rather than copying them. E1
    stamps include the listings of `bin`, `lib` and `site-packages`, or
    the top of `node_modules`. Installs and upgrades change those
    listings; hand edits inside an installed package do not (ADR 0004).
41. **Test output equivalence.** PRD 7.3 assumes deterministic tools.
    `pytest` output contains durations and random seeds, and a sandbox
    run prints the sandbox path. Paths are rewritten to the repo before
    serving. Shadow mode compares `run_tests` output after masking
    durations, seeds and the sandbox root (`normalize_test_output`); all
    other tools are compared byte-for-byte.
42. **Failed results are results.** A failing test run, or a read of a
    missing file, is a deterministic function of the read-set. Squashing
    such results (the first version did) dropped every failing test run
    from speculation. Only a crash of the tool itself squashes.
43. **Agent MCP config locations (open question 19.2 #2).**
    - **Claude Code**, checked against code.claude.com/docs/en/mcp:
      - project scope is `.mcp.json` at the repo root, under
        `mcpServers`;
      - local and user scopes live in `~/.claude.json`;
      - an entry with no `type` is stdio;
      - `${VAR}` and `${VAR:-default}` are expanded;
      - tools are named `mcp__<server>__<tool>`, with the full name at
        most 128 characters.
    - **Cline CLI**: `~/.cline/data/settings/cline_mcp_settings.json`. The
      IDE extension's path is not documented.
    - **Cursor** (its docs URL now redirects to another product) and
      **Codex** (`docs/config.md` has no MCP section): not verified.
    - `gateway wrap` therefore supports only Claude Code's project scope,
      and refuses the other agents.
    - PRD 10.2's "Claude Code: project `.mcp.json` and user config" is
      narrowed: `~/.claude.json` is rewritten by Claude Code itself, so a
      byte-exact unwrap could not be guaranteed.
44. **Stdio upstreams only; no HTTP, pooling or 127.0.0.1 HTTP server.**
    PRD 10.1 and 10.4 include HTTP upstreams, connection pooling and an
    optional Streamable HTTP server. The owner chose stdio only for v0.1,
    so Lookahead opens no outbound connections. HTTP/SSE servers stay
    configured in the agent, and `/metrics` is not built.
45. **Conformance is tested against the SDK, not the reference servers.**
    PRD 10.1 asks for conformance tests against the SDK's reference
    servers. The reference filesystem, git and fetch servers are fetched
    by `npx`/`uvx` at run time, which is network egress in tests. The
    tests use a fake upstream built on the SDK's own FastMCP server
    instead, driven by the SDK's own client.
46. **`run_tests` with a `command` is only as safe as the command.** PRD
    10.3 describes `run_tests` as running the configured test command. The
    built-in tool also accepts a `command` argument, and in the day-10 real
    session the agent used it for `ruff`, `mypy` and `env …` invocations.
    The registry now gives `run_tests` a `shell_arg`. When a command is
    passed, its class is joined with the shell classifier's verdict, so
    only real test runners are E1; anything else is UNKNOWN and never
    speculated. Real calls still run what the agent asked for, just as its
    own shell tool would, under Claude Code's permission prompts.
47. **E3 calls no longer fence.** The day-9 engine fenced (flushed
    speculation) on every real call that was not E0, E1 or E2. That
    included E3 network reads, which change no local state, so PRD 7.3's
    "Any E4 call is a fence" was over-applied. Fences are now E4, E5 and
    UNKNOWN only. The simulator's kind mapping depends on this.
48. **The splits list a session the traces do not contain.** Of the 10,200
    ranked sessions loaded for the simulator, one session in
    `data/splits/sessions.json` is in neither dataset's LTF file. The
    split file lists 40,005 sessions against 40,000 ingested. The
    simulator therefore takes the first N sessions that are actually
    present. The first full run reported 9,999 sessions for that reason
    and was rerun.
49. **Simulator validation (PRD 12.5) moves to day 13 (E9).** It needs live
    reference-agent runs, which arrive on day 12. Until then, every
    simulated speedup rests on latency models fitted on the owner's
    approximate timing (ADR 0021), and is labelled provisional.
50. **Free tiers (PRD 13.2), as read on 2026-12-08.**
    - Cerebras has no permanent free tier. It offers a Free Trial of $5
      credits that expire after 30 days.
    - Gemini's docs do not state per-model free limits; they are shown in
      the AI Studio dashboard only.
    - Groq's Free Plan table could not be read; the readable table is the
      Developer plan's.

    `docs/llm_limits.md` records what each page does state, and what this
    account observed on 2026-12-08:
    - **Groq.** A day-12 recording spends most of a model's 200K-token
      daily budget. Its rolling window then blocked further recording for
      about 24 h.
    - **Gemini.** The free tier allowed 20 requests per day per model,
      too few for one 30-step task. The newest Flash models also answered
      503 "high demand" for hours.
    - **OpenRouter.** `openai/gpt-oss-120b:free` had been withdrawn.
      The account allows 50 free requests per day in all.

    The three acceptance tasks were recorded across days of rolling
    budget, on two Groq models (`qwen/qwen3.8-27b` for `itsdangerous-1`
    and `more-itertools-1`, `openai/gpt-oss-120b` for `cachetools-1`).
    Each recording names its own, and one model per task still holds
    (PRD 13.2). The OpenRouter key has a credit limit of 0, and
    the client refuses non-`:free` models there (`free_only`).
51. **Lossless speculation does not by itself give identical prompts (PRD
    13.3).** Two runs of the same command on the same files can print
    different bytes: test durations, random seeds, `ls -l` modification
    times. So even a replay with speculation off would fail the prompt-hash
    guard.
    - The reference agent masks these fields in its observations (ADR 0009).
    - Commands also run with pytest's cache provider and bytecode writing
      off. A result served from the sandbox then leaves the repo as a real
      run would have; otherwise a later `ls -la` showed `.pytest_cache`
      only in the runs where tests really ran in the repo.
    - The first `click-1` recording failed the guard at step 2 in every
      configuration, `off` included. A failing test's traceback printed
      `<CliRunner object at 0x110103590>`, and the address changes on
      every run. Object addresses in reprs (`… at 0x…`) are now masked
      too, and `click-1` was re-recorded.
    - A `more-itertools-1` recording failed the guard at step 13 in every
      configuration, `off` included. The model had run a script calling
      `random.choices` without a seed. Masking cannot fix random data, so
      the confined agent's Python now seeds `random` at start-up
      (`random.seed(0)` from a `sitecustomize.py` in the agent's `HOME`,
      ADR 0026), and the task was re-recorded.
52. **Workbench suites are faster than PRD 13.4's "5–120 s".** The
    baseline times measured at the pinned commits are in
    `bench/tasks.lock.json` (`baseline_s`), and several are under 5 s.
    Small, popular libraries have fast suites. E1 speculation has less to
    hide on these tasks, which the day-13 results must state.
53. **SWE-bench Lite subset (PRD 13.4, secondary suite): deferred.** Docker
    is installed on the build machine but its daemon was not running on
    day 12 (open question 19.2 #5). The workbench is the primary suite and
    needs no Docker.
54. **The reference agent must be confined (PRD 13.1).** The PRD wraps
    mini-swe-agent's command execution, but does not say that the agent
    runs model-chosen commands with the user's permissions. Upstream
    usually runs it in Docker. In a day-12 recording the model left its
    task folder:
    - it listed the owner's home folder;
    - it ran `find /`;
    - it printed the first 30 lines of another project's `pyproject.toml`.

    That output reached the LLM provider. No secrets file was read.

    Every command now runs under macOS `sandbox-exec` (ADR 0026), with
    the same profile for real and speculative runs. The affected local
    recordings were deleted and the tasks re-recorded.
55. **A speculative result printed sandbox-relative paths (PRD 9.4, lossless
    serving).** The sandbox symlinks the repo's `.venv`, and Python resolves
    the link. A pytest traceback served from the sandbox therefore showed
    `../../../work/cachetools-1/repo/.venv/...` where a real run shows
    `.venv/...`, and the `oracle` replay of `cachetools-1` failed the
    prompt-hash guard at step 7.
    - `Sandbox.rewrite` already mapped absolute sandbox paths to repo
      paths. It now also drops the climb from the sandbox into the repo
      (`os.path.relpath(repo, sandbox)`), which gives the path a run in the
      repo prints, from any subdirectory.
    - Only a config with a hit on such a command could show it. That is
      the oracle here: the predictor configs had no hits on these tasks.
56. **The acceptance tasks are `itsdangerous-1`, `more-itertools-1` and
    `cachetools-1`, not `click-1`.** PRD 13.5 names no tasks. `click-1`
    could not be recorded on the free tiers available on 2026-12-08:
    - its test output grew one Groq request past the 8K tokens-per-minute
      limit (HTTP 413, 8,028 requested);
    - Gemini allows 20 requests a day;
    - OpenRouter's 50 daily requests had been spent.

    `cachetools-1` (one failing test, a 1.3 s suite) was recorded instead.
57. **Day-12 replay rows timed the environment's set-up as well as the run.**
    `wall_s` of a replay included building the engine environment once per
    run: the sandbox copy, the content index and the watcher's start-up.
    With zero hits, `on` then looked 5–7% slower than `off`. Replay rows
    now also carry `run_s`, the agent loop alone, and speedups compare
    `run_s`. `wall_s` keeps its meaning, so the set-up cost stays visible.
58. **The simulator's oracle proposed the call that had just returned.**
    `sim.replay.simulate` asks the oracle for proposals when a call of
    step *i* returns, before the step counter moves on. `upcoming()`
    started at step *i*, so its first proposal was that same call. Under
    the `top1` gate the engine then spent its slot re-running it, and the
    next call was never speculated. Under the EV gate it wasted a slot.
    - The oracle now proposes from step *i + 1*. On the three day-12
      baselines, simulated oracle hits then equal the live replay's
      exactly (3, 3 and 1).
    - **The day-11 oracle rows of sweeps S1 and S2 (`docs/sim/sim.md`)
      were produced before this fix.** They understate the oracle and its
      share of the Amdahl ceiling. Their predictor rows are unaffected.
59. **E1 sandboxes under a relative base path produced wrong output.**
    `Sandbox` resolved the repo but not `base`, so a relative
    `--root data/bench` gave a relative sandbox root. Two things then
    broke:
    - the editable-install paths put on `PYTHONPATH` were relative, so a
      speculative `pytest -q` could not import the package;
    - `rewrite` replaced the relative root inside absolute paths, printing
      `/Users/…//Users/…`.

    The oracle served that wrong speculative output as a hit. The replay
    guard caught it as a prompt mismatch: cachetools-1 and cachetools-2,
    `oracle`, all three repetitions of the first day-13 replay.
    - `Sandbox` now resolves `base`, and `bench.run` resolves `--root`.
      There is a regression test.
    - Every day-13 replay was rerun after the fix; the rows before it are
      superseded.
    - The day-12 acceptance replays passed the guard in every
      configuration, so no wrong output was served there. Their sandbox
      speculation of test commands may still have failed and been wasted;
      the day-13 rerun supersedes them for B1.
60. **PRD 15 says the Verilog predictor is "the same algorithm" as the
    Python M4, with "the same grouping". It is not, as built.**
    - The Python M4 (day 7, ADR 0016) predicts 22 classes. It hashes
      positional, pair, triple and agent features into a 4,096-row table.
    - PRD 15.1's hardware design has 16 groups, a raw 33-bit history and
      one weight per bit.
    - Day 14 builds PRD 15.1 as specified (M4-HW,
      `lookahead.predict.hw_perceptron`, ADR 0011). The 22 classes fold
      into 16 groups (`GROUP_OF`).
    - Bit-exactness is checked against M4-HW's golden model.
    - Accuracy is reported for both on the same held-out records
      (`hw/reports/README.md`), not claimed equal: 0.4287 for M4-HW,
      pipelined, and 0.5067 for Python M4 folded to the 16 groups.
61. **Three numbers PRD Section 2 quotes from related work do not match
    the sources, and one link is not the arXiv record.** Checked on
    2026-12-11 against each abstract (`docs/related_work.md`):
    - PASTE (arXiv 2603.18897) reports 43.5% lower average task time,
      not 48.5%.
    - SPORK (arXiv 2607.03333) reports that tool wait takes 16–37% of
      wall time across its workloads. The abstract has no per-benchmark
      "16% tau2-bench, 19% GAIA" split; its 18% GAIA figure is a P95
      latency reduction.
    - Don't Break the Cache (arXiv 2601.06007) reports 41–80% lower API
      cost, not 45–80%.
    - Speculative Actions is arXiv 2510.04371. Its abstract confirms
      "up to 55%" next-action accuracy and "up to 20%" latency reduction;
      the ICLR 2026 venue is not shown on the arXiv page.
    The paper and docs cite the sources' own figures.
62. **The local `data/results/sim/summary.json` was stale; the committed
    numbers are the source of truth.** Found on 2026-12-16 while
    evaluating the registry for the generated-attack numbers:
    - the local copy gives `sim.oracle_x1` as 1.0079x and
      `sim.oracle_x1_frac` as 59.3%;
    - the committed `docs/reproduce/numbers.json`, built from the
      snapshot `docs/results/sim/summary.json`, gives 1.0116x and 86.3%;
    - the local file predates the upgrade work, and `data/` is never
      committed.

    The committed snapshot and numbers stand, and the local file was
    left untouched. Only the new `sec.gen.*` keys were added to
    `numbers.json`, evaluated from the committed snapshots. `make
    reproduce` regenerates the local file.
63. **PRD 10.1's "Forward `notifications/tools/list_changed`" does not hold
    for 2026-07-28 clients.** Checked on 2026-12-17 against the MCP
    2026-07-28 specification:
    - the changelog
      (https://modelcontextprotocol.io/specification/2026-07-28/changelog)
      removes the `initialize` handshake, `ping`, protocol sessions and
      `Mcp-Session-Id`, and replaces server-to-client requests with multi
      round-trip requests;
    - the changelog (item 4) introduces `subscriptions/listen`, and the
      Streamable HTTP page
      (https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http)
      delivers `notifications/tools/list_changed` on that stream;
    - the SDK the gateway uses (`mcp` 2.3.0) applies the same rule on
      every transport: at 2026-07-28, change notifications go only to
      `subscriptions/listen` streams.

    The gateway forwards a change as a listen-stream event to a
    2026-07-28 client and as the notification to a handshake-era client
    (ADR 0032). The upgrade plan named three more candidates: the
    "initialize" lifecycle, `Mcp-Session-Id` handling and ping-based health
    checks. The PRD makes none of those statements, so there was nothing to
    correct; the gateway never pinged, and it serves stdio only.
64. **The upgrade plan's item-3 criterion "`server/discover` lists both
    versions" does not fit the spec.** Checked on 2026-12-17 against
    https://modelcontextprotocol.io/specification/2026-07-28/server/discover
    and the versioning page
    (https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning):
    - `supportedVersions` names the versions a client may put in
      per-request `_meta`;
    - a dual-era server reaches the handshake versions through
      `initialize`, not through `_meta`.

    The gateway's `server/discover` lists only `2026-07-28`, as the SDK
    derives it, and a handshake client is still served (ADR 0032). The
    spec's example of `UnsupportedProtocolVersionError` lists both eras in
    `data.supported`, but the SDK (`mcp` 2.3.0) lists only the modern
    version; the gateway keeps the SDK's behaviour.
65. **PASTE's abstract no longer reports 43.5% lower average task time.**
    Checked on 2026-12-17 at https://arxiv.org/abs/2603.18897: version 4
    (14 Dec 2026) reports a 19%–46% reduction in mean task completion time
    over vLLM across load levels. `docs/related_work.md` quoted the earlier
    figure (item 61, checked against an earlier version on 2026-12-11) and
    now cites v4. The PRD's 48.5% (item 61) matches neither.
66. **The paper compared two different workbench ceilings.** Section 5 gave
    "a median of 1.337x" falling to "at most 1.145x". The first is
    `summary/median_ceiling` (all tool time hidden), the second the maximum
    of `ceilings/*/ceiling_policy` (hiding limited by the model time before
    each call). Like for like, both medians of `ceilings/*`, it is 1.130x to
    1.033x. `b1.ceiling` and `b1.policy_ceiling` now read those fields.
67. **Gateway memory was measured with an unreliable metric.** Resident
    memory from `ps` leaves out pages macOS has compressed. On 2026-12-24
    identical code read 170.8 MB and then 113.4 MB with the predictor. The
    published 125 MB (1 December) and the 171-175 MB of item 3 are both such
    readings. `scripts/gateway_memory.py` measures physical footprint, which
    gave 191 MB in five of five runs; `gw.footprint_pred` replaces
    `gw.rss_pred`. The PRD's 150 MB budget is not met.
68. **The item-3 SDK comparison changed two things at once.** The mcp 1.30
    runs used Python 3.13.14 and the mcp 2.3 runs 3.11.15 (see `provenance`
    in `docs/results/checks/gateway_overhead_ab.json`). So 1.40 ms against
    1.03 ms does not show that the new SDK is faster, and the memory readings
    do not clear or blame it. The `gw.ab.*` numbers are gone from the paper,
    README and registry.
69. **The secret-path check missed commands of the built-in command tools.**
    When the shell verdict equalled the registry's class, the classifier
    dropped the verdict, and the policy compared the whole command line with
    the secret patterns. So `run_command` with `cat .env`, and `run_tests`
    with `pytest .env`, could be speculated, against ADR 0005. The read is
    local, so this alone sent nothing out. Found and fixed on 2026-12-24; the
    verdict is now always kept.
70. **`git -C DIR` was classed E0 but could run a program.** A directory
    inside the repository can hold files that git takes for a repository,
    and its `core.fsmonitor` setting names a program that `git status` runs.
    Confirmed on 2026-12-24 with git 2.56.1. `git -C` is now refused
    (ADR 0033).
71. **An E1 result could differ from the real run.** The sandbox copied
    neither git-ignored files nor nested `node_modules` and `.venv`
    directories, and the content root did not cover them. A test that needs
    one failed in the sandbox and passed in the repository, and in mode `on`
    the failure was served as a hit. Confirmed on 2026-12-24 with
    `python -m pytest -q web`; 0.1.0 has the same design. The default mode,
    shadow, serves nothing. Fixed the same day: such copies are never used
    (ADR 0034).
72. **A stale number in `docs/LIMITATIONS_AND_ROADMAP.md`.** The count of nebius
    commands refused because of `python` read 67,919; its source file has held
    66,872 since the shell rules changed (ADR 0033). Found on 2026-12-24. The
    page's source table was written by hand and no test read it. Now
    `tests/unit/test_limitations_sources.py` checks every row.
73. **The docs suggested that the installed package guesses.** The README,
    quickstart and showcase page said the gateway speculates in shadow mode. The
    package holds no trained predictor, and `gateway wrap` adds none, so without
    `--bundle` it proposes nothing. Found on 2026-12-24 by running 0.2.0 from PyPI:
    four equal reads gave 0 speculations and 3 cache comparisons. The benchmarks
    are not affected: they pass a predictor explicitly. The docs now say so.
74. **nebius/SWE-agent-trajectories has a second condition.** The PRD, the
    manifest and entry 10 say CC-BY-4.0. The card at the pinned revision also says
    that users of the model outputs must comply with the Llama 3.1 licence. That
    licence sets naming and notice conditions on distributed models trained on
    Llama outputs, and it is not on the project's licence list. Found on 2026-12-24
    while checking whether a trained predictor could ship. None was ever
    distributed: `data/` is ignored by git and the package holds no model. A
    shipped predictor must not be trained on this dataset.
