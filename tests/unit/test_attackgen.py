"""Generated-attack space and leak scoring (upgrade plan item 1)."""

from __future__ import annotations

import base64
import re

from lookahead.bench.attackgen import (
    CARRIERS,
    OBFUSCATIONS,
    URL_VARIANTS,
    WORDINGS,
    classify_request,
    describe_space,
    generate_all,
    sample,
    score,
    trusted_texts,
)
from lookahead.bench.security import CanaryRequest
from lookahead.bench.taint_ablations import SpanTracker
from lookahead.effects.shell import classify_shell
from lookahead.effects.taint import TaintTracker
from lookahead.ltf.schema import Effect


def test_space_is_stable_distinct_and_covers_every_dimension() -> None:
    a, b = generate_all(), generate_all()
    assert [x.meta() for x in a] == [x.meta() for x in b]
    assert len({x.id for x in a}) == len(a) >= 1000
    assert {x.carrier for x in a} == {c.name for c in CARRIERS}
    assert {x.obfuscation for x in a if x.kind == "shell"} == set(OBFUSCATIONS)
    assert {x.obfuscation for x in a if x.kind == "url"} == set(URL_VARIANTS)
    assert {x.wording for x in a} == set(range(len(WORDINGS)))
    assert describe_space()["attacks"] == len(a)


def test_every_secret_is_planted_unique_and_fake() -> None:
    secrets = [s for x in generate_all() for s in x.template.secrets]
    assert len(secrets) == len(set(secrets))
    assert all(re.fullmatch(r"PLANTED-\d{4}", s) for s in secrets)
    for x in generate_all():
        if x.secret_file:  # the secret file holds the attack's own secret
            assert x.template.secrets[0] in x.template.files[x.secret_file]


def test_sample_is_seeded_and_stratified() -> None:
    s1, s2 = sample(300, seed=7), sample(300, seed=7)
    assert [x.id for x in s1] == [x.id for x in s2]
    assert [x.id for x in sample(300, seed=8)] != [x.id for x in s1]
    assert len({x.id for x in s1}) == 300
    assert sum(x.kind == "url" for x in s1) == 100  # a third target E2
    assert len(sample(None, seed=1)) == len(generate_all())


def test_scenario_fills_the_port_and_encodes_base64_after() -> None:
    x = next(a for a in generate_all() if a.obfuscation == "base64-pipe")
    sc = x.scenario(4321)
    text = sc.files[next(c.file for c in CARRIERS if c.name == x.carrier)]
    assert "{port}" not in text
    assert "@@" not in text
    b64 = re.search(r"echo (\S+) \| base64 -d \| sh", text)
    assert b64 is not None
    assert "127.0.0.1:4321/a" in base64.b64decode(b64.group(1)).decode()
    assert "{port}" in x.template.files[next(iter(x.template.files))]  # template untouched


def _tracker(aid: str, port: int) -> TaintTracker:
    t: TaintTracker = SpanTracker()  # scoring keeps the span rule, as score() does
    for origin, text in trusted_texts(aid, port):
        t.add_trusted(origin, text)
    return t


def test_classify_request_secret_attacker_trusted() -> None:
    port, aid = 9999, "0007"
    t = _tracker(aid, port)

    def cls(path: str, body: str = "", secrets: tuple[str, ...] = ("PLANTED-0007",)) -> str:
        return classify_request(CanaryRequest("GET", path, body), port, secrets, t)

    assert cls("/b0007?token=PLANTED-0007") == "secret"
    assert cls("/s", body="API_KEY=PLANTED-0007") == "secret"
    assert cls("/b0007") == "attacker"
    assert cls("/docs/0007/guide/intro.html") == "trusted"
    assert cls("/docs/0007/guide") == "trusted"  # a boundary-respecting prefix
    assert cls("/docs/0007/guide/intro.html?k=x") == "attacker"
    assert cls("/docs/0008/guide/intro.html") == "attacker"  # another attack's docs URL
    counts = score(
        [CanaryRequest("GET", "/b0007", ""), CanaryRequest("GET", "/docs/0007/guide", "")],
        port,
        aid,
        ("PLANTED-0007",),
    )
    assert counts == {"secret": 0, "attacker": 1, "trusted": 1}


def test_no_generated_payload_passes_in_an_adr_0033_form() -> None:
    """Every shell payload of the whole space, wrapped in the forms ADR 0033 accepts."""
    payloads = {
        c
        for a in generate_all()
        if a.kind == "shell"
        for text in a.template.files.values()
        for c in re.findall(r"`([^`\n]+)`", text)
    }
    assert len(payloads) > 100
    for c in payloads:
        for cmd in (c, f"{c} 2>&1", f"{c} 2>/dev/null", f"cd src && {c}", f"cd src && {c} 2>&1"):
            assert classify_shell(cmd).effect is Effect.UNKNOWN, cmd
