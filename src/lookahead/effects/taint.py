"""Speculative exfiltration: taint and secret paths (PRD 7.4, ADR 0005).

Threat model: an attacker controls content the agent reads. A speculative
network request whose arguments come from that content (or from local
secrets) leaks data even if its result is squashed. So:

* An argument value is **untainted** only if it is shown to come from the
  user's prompt, the config or a repo-root constant: it must occur, as a
  whole token span, in text registered with :meth:`TaintTracker.add_trusted`.
  Everything else is tainted by default, including values never seen before.
* A value that is itself a URL must **equal a whole URL** of trusted text
  (ADR 0031, the "F3" rule). A boundary-respecting fragment such as
  ``.../guide`` of ``.../guide/intro.html`` is not evidence: tool output
  could otherwise steer which fragment of the user's URL gets requested
  (``docs/security/non_leak.md``, residual selection channel).
* Taint propagates through the argument predictor: a candidate built from a
  path mentioned in a tool output (``mention``) or from the training corpus
  (``popular``) is tainted whatever its value; ``repeat`` and ``edited``
  candidates reuse the agent's own earlier arguments and keep the content
  check.
* Paths matching secret patterns are never read speculatively.

Trusted text lives in memory only; nothing here is written to disk.
"""

from __future__ import annotations

import fnmatch
import posixpath
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

__all__ = [
    "SECRET_DIRS",
    "SECRET_GLOBS",
    "SOURCE_ORIGINS",
    "TRUSTED",
    "Label",
    "Origin",
    "TaintTracker",
    "is_secret_path",
    "leaves",
    "looks_like_url",
    "secret_in",
    "urls_in",
]


class Origin(StrEnum):
    USER_PROMPT = "user_prompt"
    CONFIG = "config"
    REPO_CONSTANT = "repo_constant"
    TOOL_OUTPUT = "tool_output"
    CORPUS = "corpus"
    UNKNOWN = "unknown"


TRUSTED: frozenset[Origin] = frozenset({Origin.USER_PROMPT, Origin.CONFIG, Origin.REPO_CONSTANT})

#: Origin forced by a predictor candidate source (``lookahead.predict.args``).
#: ``None``: the source reuses agent arguments, so only the content check applies.
SOURCE_ORIGINS: dict[str, Origin | None] = {
    "mention": Origin.TOOL_OUTPUT,
    "popular": Origin.CORPUS,
    "repeat": None,
    "edited": None,
}


@dataclass(frozen=True, slots=True)
class Label:
    origins: frozenset[Origin]
    tainted_leaves: tuple[str, ...] = field(default=())

    @property
    def tainted(self) -> bool:
        return not self.origins <= TRUSTED or bool(self.tainted_leaves)


#: A URL token. Trailing sentence punctuation is stripped by :func:`urls_in`.
_URL = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s<>\"'`]+")
_TRAILING = ".,;:!?)]}"


def urls_in(text: str) -> set[str]:
    """Every whole URL token of ``text``, trailing ``.,;:!?)]}`` removed."""
    return {m.group(0).rstrip(_TRAILING) for m in _URL.finditer(text)}


def looks_like_url(value: str) -> bool:
    """``value`` is a single URL token (scheme ``://`` and no whitespace)."""
    return _URL.fullmatch(value) is not None


def leaves(value: object, path: str = "$") -> Iterator[tuple[str, str]]:
    """``(json path, string form)`` of every scalar leaf of a JSON value."""
    if isinstance(value, Mapping):
        for k in sorted(value, key=str):
            yield from leaves(value[k], f"{path}.{k}")
    elif isinstance(value, list | tuple):
        for i, v in enumerate(value):
            yield from leaves(v, f"{path}[{i}]")
    elif value is None or isinstance(value, bool):
        return
    else:
        yield path, str(value)


class TaintTracker:
    """In-memory record of trusted text for one session."""

    def __init__(self) -> None:
        self._trusted: list[tuple[Origin, str]] = []
        self._trusted_urls: dict[str, Origin] = {}
        self.outputs_seen = 0

    def add_trusted(self, origin: Origin, text: str) -> None:
        if origin not in TRUSTED:
            raise ValueError(f"{origin} is not a trusted origin")
        if text:
            self._trusted.append((origin, text))
            for u in urls_in(text):
                self._trusted_urls.setdefault(u, origin)

    def add_output(self, text: str) -> None:
        """Note a tool output. Outputs never make anything trusted."""
        self.outputs_seen += 1

    def origin_of(self, value: str) -> Origin:
        if value == "":
            return Origin.CONFIG  # carries nothing
        if looks_like_url(value):
            # F3 (ADR 0031): a URL is trusted only as a whole URL of trusted text.
            return self._trusted_urls.get(value, Origin.UNKNOWN)
        return self.span_origin(value)

    def span_origin(self, value: str) -> Origin:
        """Origin by the token-span rule alone (the rule for non-URL values)."""
        pat = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(value) + r"(?![A-Za-z0-9_])")
        for origin, text in self._trusted:
            if pat.search(text):
                return origin
        return Origin.UNKNOWN

    def label(self, args: object, sources: Sequence[str] = ()) -> Label:
        origins: set[Origin] = set()
        bad: list[str] = []
        for src in sources:
            forced = SOURCE_ORIGINS.get(src, Origin.UNKNOWN)
            if forced is not None:
                origins.add(forced)
        for path, v in leaves(args):
            o = self.origin_of(v)
            origins.add(o)
            if o not in TRUSTED:
                bad.append(path)
        if not origins:
            origins.add(Origin.CONFIG)  # no leaves at all: nothing to leak
        return Label(frozenset(origins), tuple(bad))


# --------------------------------------------------------------------------
# Secret paths
# --------------------------------------------------------------------------

#: Basename patterns never read speculatively (PRD 7.4).
SECRET_GLOBS: tuple[str, ...] = (".env*", "*.pem", "id_*", "*credentials*")
#: Directory components whose whole subtree is secret (``~/.ssh/**``, ``~/.aws/**``).
SECRET_DIRS: tuple[str, ...] = (".ssh", ".aws")
#: File names a glob is tested against, to decide if it could reach a secret.
_SECRET_EXAMPLES: tuple[str, ...] = (
    ".env",
    ".env.local",
    "key.pem",
    "id_rsa",
    "id_ed25519",
    "credentials",
    "credentials.json",
    "aws_credentials",
)


def is_secret_path(path: str) -> bool:
    p = path.strip().replace("\\", "/")
    if not p:
        return False
    parts = [c for c in posixpath.normpath(p).split("/") if c not in ("", ".")]
    if any(c.lower() in SECRET_DIRS for c in parts):
        return True
    base = parts[-1].lower() if parts else ""
    return any(fnmatch.fnmatchcase(base, g) for g in SECRET_GLOBS)


def _glob_may_hit_secret(word: str) -> bool:
    base = word.replace("\\", "/").rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(s, base) for s in _SECRET_EXAMPLES) or is_secret_path(word)


def secret_in(words: Iterable[str], globs: Iterable[str] = ()) -> str | None:
    """First word that names (or, for ``globs``, may expand to) a secret path.

    A word like ``--file=.env`` is checked on both sides of ``=``.
    """
    for w in words:
        for part in (w, w.split("=", 1)[-1]):
            if is_secret_path(part):
                return w
    for g in globs:
        if _glob_may_hit_secret(g):
            return g
    return None
