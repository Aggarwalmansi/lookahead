"""The day-7 predictor as the engine's candidate source (PRD 8.6, 9.1 step 5).

``BundleSource`` feeds every real call and result to a
:class:`lookahead.predict.runtime.Predictor`, built from a trained bundle.
It turns the predictor's candidates back into concrete calls.

**Featurisation.** This is the same pipeline the training data went
through: arguments are canonicalised (``ltf.canonical``), path fields are
hashed (``predict.events``), and output features (paths mentioned, test
failures, tracebacks) come from ``ingest.claude_code_logs.output_features``.

**Concretising a candidate.** The predictor works on hashes, so a
candidate becomes a runnable call when:
- its signature is one the session already called (a ``repeat``), giving
  the same concrete call; or
- its path hash is one seen in an argument or a tool output (``mention``,
  ``edited``), giving a built-in ``read_file`` of that path.

Anything else (for example a ``popular`` call from the training corpus) is
dropped. The hash-to-path table lives in memory only.
"""

from __future__ import annotations

from typing import Any

from lookahead.engine.types import BUILTIN_PACKAGE, BUILTIN_SERVER, Proposal, ToolCall, ToolResult
from lookahead.ingest.claude_code_logs import _PATH_RE, output_features
from lookahead.ltf.canonical import canonical_json, canonical_path, short_hash
from lookahead.ltf.vocab import classify_mcp
from lookahead.predict.events import MAX_MENTIONS, Call, hash_paths, signature
from lookahead.predict.runtime import Predictor

#: Canonical tool of each built-in (``ltf`` vocabulary).
BUILTIN_CANONICAL: dict[str, str] = {
    "read_file": "read_file",
    "list_dir": "list_dir",
    "search_text": "search_text",
    "git_status": "git_read",
    "git_diff": "git_read",
    "git_log": "git_read",
    "run_tests": "run_tests",
}


class BundleSource:
    def __init__(self, predictor: Predictor, agent: str, repo_root: str) -> None:
        self.predictor = predictor
        self.agent = agent
        self.root = repo_root
        self.state = predictor.start(agent)
        self.seen: dict[str, ToolCall] = {}
        self.paths: dict[str, str] = {}
        self.step = 0
        self.dropped = 0

    def _canonical_tool(self, call: ToolCall) -> str:
        if call.server == BUILTIN_SERVER:
            return BUILTIN_CANONICAL.get(call.tool, "other")
        return str(classify_mcp(f"mcp__{call.server}__{call.tool}")[1].value)

    def to_call(self, call: ToolCall, result: ToolResult) -> Call:
        args = canonical_json(call.args, self.root)
        hashed, path = hash_paths(args)
        if isinstance(args, dict):
            for v in args.values():
                if isinstance(v, str) and v and not v.startswith("<external>"):
                    self.paths.setdefault(short_hash(v), v)
        text = result.content if isinstance(result.content, str) else ""
        feats: dict[str, Any] = dict(output_features(text, self.root))
        for m in _PATH_RE.findall(text):
            p = canonical_path(m, self.root)
            self.paths.setdefault(short_hash(p), p)
        return Call(
            tool=self._canonical_tool(call),
            tool_raw=call.tool,
            sig=signature(call.tool, hashed),
            args=hashed,
            path=path,
            status="ok" if result.ok else "error",
            test_failed=bool(feats.get("test_failed")),
            has_traceback=bool(feats.get("has_traceback")),
            mentions=tuple(str(m) for m in feats["paths_mentioned_hashes"][:MAX_MENTIONS]),
            step=self.step,
            first_in_step=True,
        )

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        c = self.to_call(call, result)
        self.seen[c.sig] = call
        self.predictor.update(self.state, c)
        self.step += 1

    def propose(self) -> list[Proposal]:
        _, cands = self.predictor.predict(self.state, self.agent)
        out: list[Proposal] = []
        for c in cands:
            call = self.seen.get(c.sig)
            if call is None and c.path is not None and c.tool == "read_file":
                p = self.paths.get(c.path)
                if p is not None and not p.startswith("<external>"):
                    call = ToolCall(BUILTIN_SERVER, "read_file", {"path": p}, BUILTIN_PACKAGE)
            if call is None:
                self.dropped += 1
                continue
            out.append(Proposal(call, c.p, c.sources))
        return out
