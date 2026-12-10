"""Reference agent parts: prompts, LLM client, rate limiter, fallback,
record/replay files, seeded-bug mutation, run_command (day 12)."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest

from lookahead.agent import prompts
from lookahead.agent.fallback import AllProvidersFailed, FallbackChain, Target
from lookahead.agent.llm import (
    Completion,
    DailyCapReached,
    LLMError,
    Message,
    ModelLimits,
    OpenAICompatClient,
    Provider,
    RateLimiter,
    RetryableError,
    load_dotenv,
    load_providers,
    parse_completion,
)
from lookahead.agent.oracle import RecordingOracle
from lookahead.agent.record_replay import (
    ModelSwitched,
    RecordedCall,
    Recording,
    RecordingModel,
    ReplayExhausted,
    ReplayMismatch,
    ReplayModel,
    TokenLatency,
    request_hash,
)
from lookahead.bench import mutate
from lookahead.bench.tasks import failures, tasks_digest
from lookahead.effects.classify import Classifier, ServerRef
from lookahead.engine.executor import LocalTools, split_command_result
from lookahead.engine.readsets import read_spec
from lookahead.engine.types import BUILTIN_PACKAGE, ToolCall, ToolResult

MSGS: list[Message] = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]


def run(coro: object) -> object:
    return asyncio.run(coro)  # type: ignore[arg-type]


# -- prompts --------------------------------------------------------------------------


def test_actions_and_observations() -> None:
    f = prompts.ACTION_FENCE
    assert prompts.parse_actions(f"t\n```{f}\nls -la\n```") == ["ls -la"]
    assert prompts.parse_actions("no action") == []
    assert len(prompts.parse_actions(f"```{f}\na\n```\n```{f}\nb\n```")) == 2
    assert prompts.parse_actions("```bash\nls\n```") == []  # only the agent's own fence
    obs = prompts.observation(0, "ok\n")
    assert obs == "<returncode>0</returncode>\n<output>\nok\n</output>"
    big = prompts.observation(1, "x" * 20_000)
    assert "10000 characters elided" in big
    assert "<exception>" in prompts.observation(None, "")
    assert prompts.is_submission(0, f"\n{prompts.SUBMIT_SENTINEL}\nrest")
    assert not prompts.is_submission(1, prompts.SUBMIT_SENTINEL)
    assert "sed -i ''" in prompts.instance("t", "Darwin", "1", "arm64")
    assert "sed -i ''" not in prompts.instance("t", "Linux", "1", "x86_64")
    assert prompts.FORMAT_ERROR.format(error="e", n=2).count("found 2 actions") == 1


def test_normalisation_masks_only_volatile_fields() -> None:
    ls = "-rw-r--r--  1 u  staff  32 Dec  8 14:03 mod.py\ndrwxr-xr-x  2 u staff 64 Jan 12  2025 d"
    out = prompts.normalise_output(ls)
    assert "<mtime> mod.py" in out
    assert "<mtime> d" in out
    assert "32" in out
    assert prompts.normalise_output("5 passed in 0.12s") == "5 passed in <t>"
    assert prompts.normalise_output("def f(a, b): return a + b") == "def f(a, b): return a + b"
    a = "runner = <click.testing.CliRunner object at 0x110103590>"
    assert prompts.normalise_output(a) == "runner = <click.testing.CliRunner object at 0x<addr>>"
    assert prompts.normalise_output("<function f at 0x7f>") == "<function f at 0x<addr>>"
    assert prompts.normalise_output("MASK = 0xFFFF00") == "MASK = 0xFFFF00"


# -- LLM client ---------------------------------------------------------------------------


def test_providers_file_and_dotenv(tmp_path: Path) -> None:
    ps = load_providers()
    assert ps["groq"].base_url == "https://api.groq.com/openai/v1"
    assert ps["cerebras"].key_env == "CEREBRAS_API_KEY"
    assert ps["ollama"].key_env is None
    env = tmp_path / ".env"
    env.write_text("# c\nGROQ_API_KEY='abc'\nEMPTY=\nX=1=2\n")
    assert load_dotenv(env) == {"GROQ_API_KEY": "abc", "X": "1=2"}
    assert load_dotenv(tmp_path / "missing") == {}


def test_parse_completion() -> None:
    body = {
        "model": "m-2",
        "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 3,
            "prompt_tokens_details": {"cached_tokens": 4},
        },
    }
    c = parse_completion(body, "p", "m", 0.5, {"x-ratelimit-remaining-requests": "9", "a": "b"})
    assert (c.text, c.model, c.input_tokens, c.output_tokens, c.cache_read_tokens) == (
        "hi",
        "m-2",
        10,
        3,
        4,
    )
    assert dict(c.headers) == {"x-ratelimit-remaining-requests": "9"}
    with pytest.raises(LLMError, match="malformed"):
        parse_completion({"choices": []}, "p", "m", 0.0, {})


def test_rate_limiter_windows_persist(tmp_path: Path) -> None:
    now = [1000.0]
    db = tmp_path / "u.sqlite"
    lim = ModelLimits(rpm=2, rpd=3, tpm=100)
    rl = RateLimiter(db, clock=lambda: now[0])
    assert rl.wait_s("p", "m", lim, 10) == 0.0
    rl.record("p", "m", 10)
    rl.record("p", "m", 10)
    assert rl.wait_s("p", "m", lim, 10) == pytest.approx(60.05)  # rpm full
    now[0] += 61
    assert rl.wait_s("p", "m", lim, 95) > 0 or rl.wait_s("p", "m", lim, 95) == 0.0
    rl.record("p", "m", 10)
    rl.close()
    rl2 = RateLimiter(db, clock=lambda: now[0])  # a later run sees the same day
    with pytest.raises(DailyCapReached):
        rl2.wait_s("p", "m", lim, 10)
    assert rl2.wait_s("p", "other", lim, 10) == 0.0
    now[0] += 86401
    assert rl2.wait_s("p", "m", lim, 10) == 0.0
    slept: list[float] = []

    async def sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    rl2.record("p", "m", 10)
    rl2.record("p", "m", 10)
    run(rl2.acquire("p", "m", ModelLimits(rpm=2), 1, sleep))
    assert len(slept) == 1


def client(handler: object, env: dict[str, str] | None = None) -> OpenAICompatClient:
    ps = {
        "a": Provider("a", "https://a.test/v1", "A_KEY", {"m": ModelLimits()}),
        "b": Provider("b", "https://b.test/v1", "B_KEY", {"m": ModelLimits()}),
        "local": Provider("local", "http://127.0.0.1:1/v1", None),
    }
    return OpenAICompatClient(
        ps,
        None,
        env={"A_KEY": "ka", "B_KEY": "kb"} if env is None else env,
        transport=httpx.MockTransport(handler),
    )  # type: ignore[arg-type]


def ok_body(text: str, model: str = "m") -> dict[str, object]:
    return {
        "model": model,
        "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 1},
    }


def test_client_sends_openai_request_and_maps_errors() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.host == "a.test":
            return httpx.Response(200, json=ok_body("hello"))
        return httpx.Response(429, headers={"retry-after": "7"}, json={"error": "slow"})

    c = client(handler)
    out = run(c.complete("a", "m", MSGS))
    assert isinstance(out, Completion)
    assert out.text == "hello"
    req = seen[0]
    assert req.url.path == "/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer ka"
    body = json.loads(req.content)
    assert body["temperature"] == 0.0
    assert body["stream"] is False
    assert body["messages"] == MSGS
    with pytest.raises(RetryableError) as e:
        run(c.complete("b", "m", MSGS))
    assert e.value.retry_after_s == 7.0

    def bad(req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "no such model"}})

    with pytest.raises(LLMError, match="no such model"):
        run(client(bad).complete("a", "m", MSGS))
    with pytest.raises(LLMError, match="A_KEY is not set"):
        run(client(handler, env={}).complete("a", "m", MSGS))
    assert not client(handler, env={}).available("a")
    assert client(handler, env={}).available("local")


def test_client_reads_retry_delay_from_error_body() -> None:
    quota = [
        {
            "error": {
                "code": 429,
                "details": [
                    {"@type": "type.googleapis.com/google.rpc.Help"},
                    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "74238s"},
                ],
            }
        }
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json=quota)

    with pytest.raises(RetryableError) as e:
        run(client(handler).complete("a", "m", MSGS))
    assert e.value.retry_after_s == 74238.0
    # A day-long quota moves the chain on without waiting.
    waits: list[float] = []

    async def sleep(s: float) -> None:
        waits.append(s)

    with pytest.raises(AllProvidersFailed):
        run(
            FallbackChain(client(handler), [Target("a", "m")], retries=5, sleep=sleep).complete(
                MSGS
            )
        )
    assert waits == []


def test_fallback_backoff_is_capped_not_abandoned() -> None:
    n = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal n
        n += 1
        return httpx.Response(503) if n <= 5 else httpx.Response(200, json=ok_body("ok"))

    waits: list[float] = []

    async def sleep(s: float) -> None:
        waits.append(s)

    chain = FallbackChain(
        client(handler), [Target("a", "m")], retries=6, backoff_s=1.0, max_wait_s=4.0, sleep=sleep
    )
    out = run(chain.complete(MSGS))
    assert out.text == "ok"
    assert waits == [1.0, 2.0, 4.0, 4.0, 4.0]


def test_fallback_retries_then_moves_on() -> None:
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.host)
        if req.url.host == "a.test":
            return httpx.Response(503)
        return httpx.Response(200, json=ok_body("from b"))

    waits: list[float] = []

    async def sleep(s: float) -> None:
        waits.append(s)

    chain = FallbackChain(
        client(handler), [Target("a", "m"), Target("b", "m")], retries=2, backoff_s=1.0, sleep=sleep
    )
    out = run(chain.complete(MSGS))
    assert isinstance(out, Completion)
    assert out.provider == "b"
    assert calls == ["a.test"] * 3 + ["b.test"]
    assert waits == [1.0, 2.0]
    # No key for a: skipped without a request.
    calls.clear()
    chain2 = FallbackChain(
        client(handler, env={"B_KEY": "k"}), [Target("a", "m"), Target("b", "m")]
    )
    run(chain2.complete(MSGS))
    assert calls == ["b.test"]

    def down(req: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "3600"})

    with pytest.raises(AllProvidersFailed, match="HTTP 429"):
        run(FallbackChain(client(down), [Target("a", "m")], sleep=sleep).complete(MSGS))
    assert Target.parse("openrouter:openai/gpt-oss-120b:free") == Target(
        "openrouter", "openai/gpt-oss-120b:free"
    )
    with pytest.raises(ValueError, match="provider:model"):
        Target.parse("groq")


# -- record / replay ---------------------------------------------------------------------


class Chain:
    def __init__(self, outs: Sequence[Completion]) -> None:
        self.outs = list(outs)

    async def complete(self, messages: Sequence[Message]) -> Completion:
        return self.outs.pop(0)


def comp(text: str, model: str = "m") -> Completion:
    return Completion(text, "p", model, "stop", 1, 1, None, 0.25)


def test_recording_round_trip_and_guards(tmp_path: Path) -> None:
    rec = Recording("t1")
    m = RecordingModel(Chain([comp("a"), comp("b")]), rec)  # type: ignore[arg-type]
    run(m.query(MSGS))
    run(m.query([*MSGS, {"role": "assistant", "content": "a"}]))
    p = tmp_path / "t1.rec.jsonl"
    rec.save(p)
    text = p.read_text()
    assert '"u"' not in text.replace('"user"', "")  # prompts are stored as hashes only
    back = Recording.load(p)
    assert (back.provider, back.model, len(back.calls)) == ("p", "m", 2)
    assert back.calls[0].request_hash == request_hash(MSGS)
    slept: list[float] = []

    async def sleep(s: float) -> None:
        slept.append(s)

    r = ReplayModel(back, sleep)
    assert run(r.query(MSGS)).text == "a"  # type: ignore[attr-defined]
    with pytest.raises(ReplayMismatch, match="step 1"):
        run(r.query(MSGS))
    assert slept == [0.25]
    r2 = ReplayModel(back, sleep)
    run(r2.query(MSGS))
    run(r2.query([*MSGS, {"role": "assistant", "content": "a"}]))
    with pytest.raises(ReplayExhausted):
        run(r2.query(MSGS))
    switch = RecordingModel(Chain([comp("a"), comp("b", model="other")]), Recording("t"))  # type: ignore[arg-type]
    run(switch.query(MSGS))
    with pytest.raises(ModelSwitched):
        run(switch.query(MSGS))


def test_oracle_proposes_the_next_recorded_command() -> None:
    f = prompts.ACTION_FENCE
    rec = Recording("t", calls=[])
    for i, t in enumerate([f"```{f}\nls\n```", "oops", f"```{f}\npytest -q\n```"]):
        from lookahead.agent.record_replay import RecordedCall

        rec.calls.append(RecordedCall(i, "h", t, 0.1, "p", "m"))
    assert rec.actions() == ["ls", "pytest -q"]
    o = RecordingOracle(rec.actions())
    assert o.propose()[0].call.args == {"command": "ls"}
    o.observe(o.propose()[0].call, ToolResult.of("rc=0\n"))
    assert o.propose()[0].call.args == {"command": "pytest -q"}
    assert o.propose()[0].p == 1.0
    o.observe(o.propose()[0].call, ToolResult.of("rc=0\n"))
    assert o.propose() == []


# -- seeded bugs ---------------------------------------------------------------------------

SRC = '''X = 1 + 2


def f(a, b=-1):
    """Doc with < and and."""
    if a < b and a >= 0:  # a comment with ==
        return a - b
    x = -a
    x += 1
    return x == 0 or True


class C:
    def m(self):
        return [1] + [2]
'''


def test_mutation_sites_and_apply() -> None:
    ss = mutate.sites(SRC)
    got = [(s.line, s.old, s.function) for s in ss]
    assert (1, "+", "f") not in got  # module level
    assert all(s.line != 4 for s in ss)  # default argument line
    assert all(s.line != 5 for s in ss)  # docstring
    assert (6, "<", "f") in got
    assert (6, "and", "f") in got
    assert (6, ">=", "f") in got
    assert (7, "-", "f") in got
    assert not any(s.line == 8 and s.old == "-" for s in ss)  # unary minus
    assert (9, "+=", "f") in got
    assert (10, "==", "f") in got
    assert (10, "True", "f") in got
    assert (15, "+", "C.m") in got
    lt = next(s for s in ss if s.old == "<")
    out = mutate.apply(SRC, lt)
    assert "if a <= b and a >= 0:  # a comment with ==" in out
    with pytest.raises(ValueError, match="no"):
        mutate.apply(out, lt)
    a = [s.line for s in mutate.shuffled(ss, 1, "k")]
    assert a == [s.line for s in mutate.shuffled(ss, 1, "k")]
    assert sorted(a) == sorted(s.line for s in ss)


def test_pytest_failure_parsing_and_lock_digest() -> None:
    out = (
        "..F\nFAILED tests/test_a.py::test_x - AssertionError: 1\n"
        "ERROR tests/test_b.py - ImportError\nFAILED tests/test_a.py::test_y[1-2]\n"
    )
    assert failures(out) == {
        "tests/test_a.py::test_x",
        "tests/test_b.py",
        "tests/test_a.py::test_y[1-2]",
    }
    assert tasks_digest([{"a": 1}]) == tasks_digest([{"a": 1}])
    assert tasks_digest([{"a": 1}]) != tasks_digest([{"a": 2}])


# -- run_command ----------------------------------------------------------------------------


def cmd(c: str) -> ToolCall:
    return ToolCall("lookahead", "run_command", {"command": c}, BUILTIN_PACKAGE)


@pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX shell")
def test_run_command_executes_with_exit_code_and_timeout(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hi\n")
    t = LocalTools(tmp_path, env={"PATH": "/usr/bin:/bin"}, command_timeout_s=1.0)
    r = t.run(cmd("cat a.txt; exit 3"))
    assert split_command_result(r.content) == (3, "hi\n")
    assert not r.ok
    r = t.run(cmd("sleep 5"))
    assert split_command_result(r.content) == (None, "")
    assert t.run(cmd("echo 1 took 0.5s")).digest == t.run(cmd("echo 1 took 0.9s")).digest


def test_run_command_read_sets() -> None:
    c = Classifier()
    lk = ServerRef("lookahead", "lookahead-agent")
    root = "/w/repo"
    e0 = cmd("grep -rn x src")
    spec = read_spec(e0, c.mcp(lk, "run_command", e0.args), root)
    assert spec is not None
    assert spec.trees == ("",)
    e1 = cmd("python -m pytest -q")
    spec = read_spec(e1, c.mcp(lk, "run_command", e1.args), root)
    assert spec is not None
    assert spec.content == ""
    for bad in ("cat /w/repo/a.py", "python -m pytest /w/repo/tests"):
        call = cmd(bad)
        assert read_spec(call, c.mcp(lk, "run_command", call.args), root) is None, bad


def test_free_only_provider_refuses_paid_models() -> None:
    sent: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(req)
        return httpx.Response(200, json=ok_body("ok"))

    ps = {"or": Provider("or", "https://or.test/v1", "K", {}, free_only=True)}
    c = OpenAICompatClient(ps, None, env={"K": "k"}, transport=httpx.MockTransport(handler))
    with pytest.raises(LLMError, match="free-only"):
        run(c.complete("or", "openai/gpt-oss-120b", MSGS))
    assert sent == []
    assert run(c.complete("or", "openai/gpt-oss-120b:free", MSGS)).text == "ok"
    assert load_providers()["openrouter"].free_only


def test_replay_with_a_token_latency_profile(tmp_path: Path) -> None:
    rec = Recording("t", "p", "m")
    rec.calls.append(
        RecordedCall(
            0, request_hash(MSGS), "a", 99.0, "p", "m", input_tokens=1000, output_tokens=10
        )
    )
    prof = tmp_path / "lat.json"
    prof.write_text(
        json.dumps(
            {
                "kind": "linear_tokens",
                "intercept_s": 0.5,
                "per_input_token_s": 0.001,
                "per_output_token_s": 0.01,
            }
        )
    )
    lat = TokenLatency.load(prof)
    slept: list[float] = []

    async def sleep(s: float) -> None:
        slept.append(s)

    out = run(ReplayModel(rec, sleep, latency=lat).query(MSGS))
    assert slept == [pytest.approx(1.6)]  # 0.5 + 1000 * 0.001 + 10 * 0.01
    assert out.latency_s == pytest.approx(1.6)  # not the recorded 99 s
    prof.write_text(json.dumps({"kind": "other"}))
    with pytest.raises(ValueError, match="linear_tokens"):
        TokenLatency.load(prof)


def test_first_action_only_cuts_after_the_first_block() -> None:
    from lookahead.agent.prompts import first_action_only, parse_actions

    many = (
        "THOUGHT: plan\n\n```mswea_bash_command\nls -la\n```\n\n"
        "```mswea_bash_command\nvim a.py\n```\n"
    )
    cut = first_action_only(many)
    assert cut == "THOUGHT: plan\n\n```mswea_bash_command\nls -la\n```"
    assert parse_actions(cut) == ["ls -la"]
    assert first_action_only("no action here") == "no action here"
