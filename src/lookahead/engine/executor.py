"""Lookahead's built-in tools, executed locally (PRD 10.3).

``read_file``, ``list_dir``, ``search_text``, ``git_status``, ``git_diff``,
``git_log`` and ``run_tests``. These are the tools the gateway (day 10)
serves; the engine speculates them.

``run_command`` is the reference agent's bash tool (day 12, PRD 13.1). It is
not served by the gateway. Its class is the shell classifier's verdict on
the command (registry ``shell_arg``), so only E0/E1 commands are
speculated. Its content is ``rc=<exit code>`` on the first line (``rc=timeout``
if killed), then the combined output, so the exit code is part of the
equivalence. Each is a deterministic function of the
repo (``run_tests`` up to timings), so a speculative result equals a real
one when the read-set is unchanged.

**Equivalence for shadow mode.** Results are compared on content and
status. ``run_tests`` output is compared after
:func:`normalize_test_output` masks declared volatile fields: durations,
random seeds and the run directory. This is the "non-deterministic tools"
caveat of PRD 7.3, made explicit (ADR 0004).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from lookahead.effects.shell import SPECULATIVE_ENV
from lookahead.engine.readsets import rel
from lookahead.engine.sandbox import Sandbox, kill_group
from lookahead.engine.types import BUILTIN_SERVER, ToolCall, ToolResult

MAX_READ_BYTES = 2 * 1024**2

_VOLATILE = [
    (re.compile(r"\b\d+(?:\.\d+)?\s?(?:s|ms|sec|secs|seconds)\b"), "<t>"),
    (re.compile(r"\b\d+:\d\d(?::\d\d)?(?:\.\d+)?\b"), "<t>"),  # 0:00:01.23
    (re.compile(r"(--randomly-seed=|random seed[:=]?\s*|seed=)\d+", re.I), r"\1<seed>"),
    (re.compile(r"/[^\s]*lookahead-sbx-[^\s/]+"), "<root>"),
]


def normalize_test_output(text: str) -> str:
    for pat, rep in _VOLATILE:
        text = pat.sub(rep, text)
    return text


class LocalTools:
    def __init__(
        self,
        repo: str | Path,
        test_command: str = "pytest -q",
        env: Mapping[str, str] | None = None,
        rg: str | None = None,
        command_timeout_s: float = 120.0,
        command_wrapper: Callable[[str, Path], str] | None = None,
    ) -> None:
        self.repo = Path(repo).resolve()
        self.test_command = test_command
        self.env = {**(dict(env) if env is not None else dict(os.environ)), **SPECULATIVE_ENV}
        self.rg = rg if rg is not None else shutil.which("rg")
        self.command_timeout_s = command_timeout_s
        #: ``wrap(command, cwd) -> command``: e.g. the agent's confinement.
        self.command_wrapper = command_wrapper

    # -- helpers ----------------------------------------------------------------

    def _path(self, value: Any, base: Path) -> Path | None:
        r = rel(value if value not in (None, "") else ".", str(self.repo))
        return None if r is None else (base / r if r else base)

    def _git(self, args: list[str], cwd: Path) -> tuple[str, bool]:
        r = subprocess.run(["git", "--no-pager", *args], cwd=cwd, env=self.env,
                           capture_output=True, stdin=subprocess.DEVNULL)  # fmt: skip
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
        return out, r.returncode == 0

    # -- tools ------------------------------------------------------------------

    def run(self, call: ToolCall, sandbox: Sandbox | None = None) -> ToolResult:
        if call.server != BUILTIN_SERVER:
            raise ValueError(f"not a built-in tool: {call.server}/{call.tool}")
        t0 = time.monotonic()
        c0 = os.times()
        base = self.repo
        a = call.args
        t = call.tool
        equiv: str | None = None
        if t == "read_file":
            p = self._path(a.get("path"), base)
            text, ok = self._read(p, a.get("offset"), a.get("limit"))
        elif t == "list_dir":
            p = self._path(a.get("path", "."), base)
            text, ok = self._list(p)
        elif t == "search_text":
            p = self._path(a.get("path", "."), base)
            text, ok = self._search(str(a.get("pattern", "")), p, base)
        elif t == "git_status":
            text, ok = self._git(["status", "--porcelain=v1", "-b"], base)
        elif t == "git_diff":
            extra = ["--cached"] if a.get("staged") else []
            text, ok = self._git(["diff", "--no-ext-diff", "--no-textconv", *extra], base)
        elif t == "git_log":
            n = int(a.get("max_count", 10))
            text, ok = self._git(["log", "--oneline", "--no-decorate", f"-n{max(1, n)}"], base)
        elif t == "run_tests":
            cmd = str(a.get("command") or self.test_command)
            if sandbox is not None:
                r = sandbox.run(cmd)
                text, ok, cpu = r.output, r.exit_code == 0, r.cpu_s
            else:
                text, ok, cpu = self._run_in_repo(cmd)
            equiv = f"{ok}\0{normalize_test_output(text)}"
            return ToolResult.of(text, ok, time.monotonic() - t0, cpu, equiv)
        elif t == "run_command":
            cmd = str(a.get("command") or "")
            if self.command_wrapper is not None:
                cmd = self.command_wrapper(cmd, sandbox.root if sandbox else self.repo)
            if sandbox is not None:
                r = sandbox.run(cmd, timeout_s=self.command_timeout_s, env=self.env)
                code, out, cpu = r.exit_code, r.output, r.cpu_s
            else:
                code, out, cpu = self._command_in_repo(cmd)
            text = f"rc={'timeout' if code is None else code}\n{out}"
            equiv = f"{code}\0{normalize_test_output(out)}"
            return ToolResult.of(text, code == 0, time.monotonic() - t0, cpu, equiv)
        else:
            raise ValueError(f"unknown built-in tool {t!r}")
        c1 = os.times()
        cpu = (c1.user - c0.user) + (c1.system - c0.system)
        cpu += (c1.children_user - c0.children_user) + (c1.children_system - c0.children_system)
        return ToolResult.of(text, ok, time.monotonic() - t0, cpu)

    def _read(self, p: Path | None, offset: Any, limit: Any) -> tuple[str, bool]:
        if p is None:
            return "error: path outside the repository", False
        try:
            data = p.read_bytes()[:MAX_READ_BYTES]
        except OSError as e:
            return f"error: {e.strerror}", False
        text = data.decode("utf-8", "replace")
        if offset is not None or limit is not None:
            lines = text.splitlines(keepends=True)
            start = max(0, int(offset or 0))
            end = start + int(limit) if limit is not None else None
            text = "".join(lines[start:end])
        return text, True

    def _list(self, p: Path | None) -> tuple[str, bool]:
        if p is None:
            return "error: path outside the repository", False
        try:
            names = sorted(os.listdir(p))
        except OSError as e:
            return f"error: {e.strerror}", False
        return "\n".join(n + ("/" if (p / n).is_dir() else "") for n in names), True

    def _search(self, pattern: str, p: Path | None, base: Path) -> tuple[str, bool]:
        if p is None:
            return "error: path outside the repository", False
        if self.rg:
            r = subprocess.run(
                [self.rg, "--sort", "path", "-n", "--no-heading", "--color", "never",
                 "-e", pattern, "--", str(p.relative_to(base)) if p != base else "."],
                cwd=base, env=self.env, capture_output=True, stdin=subprocess.DEVNULL,
            )  # fmt: skip
            return r.stdout.decode("utf-8", "replace"), r.returncode in (0, 1)
        try:
            rx = re.compile(pattern)
        except re.error as e:
            return f"error: {e}", False
        out = []
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for f in sorted(filenames):
                fp = Path(dirpath) / f
                try:
                    lines = fp.read_text("utf-8").splitlines()
                except (OSError, UnicodeDecodeError):
                    continue
                for i, line in enumerate(lines, 1):
                    if rx.search(line):
                        out.append(f"{fp.relative_to(base).as_posix()}:{i}:{line}")
        return "\n".join(out) + ("\n" if out else ""), True

    def _run_in_repo(self, cmd: str) -> tuple[str, bool, float]:
        c0 = os.times()
        r = subprocess.run(["/bin/sh", "-c", cmd], cwd=self.repo, env=self.env,
                           capture_output=True, stdin=subprocess.DEVNULL)  # fmt: skip
        c1 = os.times()
        cpu = (c1.children_user - c0.children_user) + (c1.children_system - c0.children_system)
        return (r.stdout + r.stderr).decode("utf-8", "replace"), r.returncode == 0, cpu

    def _command_in_repo(self, cmd: str) -> tuple[int | None, str, float]:
        """Run a shell command in the repo; kill its process group on timeout."""
        c0 = os.times()
        proc = subprocess.Popen(["/bin/sh", "-c", cmd], cwd=self.repo, env=self.env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, start_new_session=True)  # fmt: skip
        code: int | None
        try:
            out, _ = proc.communicate(timeout=self.command_timeout_s)
            code = proc.returncode
        except subprocess.TimeoutExpired:
            kill_group(proc)
            out, _ = proc.communicate()
            code = None
        c1 = os.times()
        cpu = (c1.children_user - c0.children_user) + (c1.children_system - c0.children_system)
        return code, out.decode("utf-8", "replace"), cpu


def split_command_result(content: str) -> tuple[int | None, str]:
    """``run_command`` content -> (exit code or None on timeout, output)."""
    head, _, out = content.partition("\n")
    v = head.removeprefix("rc=")
    return (None if v == "timeout" else int(v)), out
