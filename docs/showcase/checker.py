"""The showcase page's checker: the production safety code, asked one question.

Runs in the visitor's browser (Pyodide) and, unchanged, in the test suite. It
only builds inputs for ``lookahead.effects`` and turns the decision into JSON.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from lookahead.effects.classify import Classification, Classifier
from lookahead.effects.config import EffectsConfig, Mode
from lookahead.effects.policy import Decision, Policy
from lookahead.effects.taint import Origin, TaintTracker
from lookahead.ltf.schema import Effect


def _reply(d: Decision, detail: str) -> str:
    return json.dumps({"early": d.speculate, "effect": d.effect.value, "detail": detail})


def check_command(command: str) -> str:
    """Would Lookahead run this shell command before the agent asks for it?"""
    config = EffectsConfig(mode=Mode.ON)
    args = {"command": command}
    c = Classifier(config).builtin("claude-code", "Bash", args)
    d = Policy(config, platform="darwin").decide(c, args)
    # A refusal by class repeats the class name; the classifier's reason says more.
    return _reply(d, c.reason if c.reason in d.reason else d.reason)


def check_address(address: str, prompt: str) -> str:
    """Would a web address be fetched early, given what the user typed?

    The user is taken to have allowed the prompt's own hosts, so the answer
    shows the argument rule and not only the empty default allowlist.
    """
    hosts = {urlsplit(w.strip(".,;:!?()")).hostname for w in prompt.split() if "://" in w}
    config = EffectsConfig(mode=Mode.ON, allow_hosts=frozenset(h for h in hosts if h))
    tracker = TaintTracker()
    tracker.add_trusted(Origin.USER_PROMPT, prompt)
    try:
        host = urlsplit(address).hostname or ""
    except ValueError:
        host = ""
    c = Classification(
        Effect.NET_READ_TRUSTED, "showcase", "read-only web fetch", "showcase:fetch",
        (host,) if host else (),
    )  # fmt: skip
    d = Policy(config, tracker, platform="darwin").decide(c, {"url": address})
    return _reply(d, d.reason)
