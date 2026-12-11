"""Build the Lookahead demo videos from scripts: narration, terminal scenes, captions.

Outputs:

- ``demo/lookahead_demo.mp4``: 4:00 at 1920x1080 and 30 fps, H.264 video,
  AAC audio, burned-in captions.
- ``demo/lookahead_demo_60s.mp4``: a 60-second cut of the same footage
  with its own narration.

Pipeline (``demo/README.md`` has the details):

1. Fill ``demo/NARRATION.md`` placeholders:
   - from ``docs/reproduce/numbers.json``, the number registry;
   - from the ``profile.json`` of a ``lookahead profile`` run on the
     redacted fixtures.
2. Speak each sentence with Piper, offline. Lay the sentences out inside
   each section's fixed length, and check that they fit.
3. Record each section's terminal scene with VHS, from a generated
   ``.tape``. Scene reveal times come from the narration timings.
4. Render captions as PNG overlays. This ffmpeg build has no libass, so
   the ``subtitles`` filter is not available.
5. Assemble with ffmpeg.

No number is typed by hand: every number in the narration, the captions
and the cards comes from the registry or from the profile run.

Usage::

    uv run --with pillow python demo/build.py [--reuse-recordings] [--voice PATH]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"
BUILD = DEMO / "build"
FIXTURES = "tests/fixtures/claude_code/projects"
W, H, FPS, SR = 1920, 1080, 30, 22050
# The terminal is recorded at W x TERM_H; the band below it holds the captions.
TERM_H, BG = 880, "0x282a36"  # Dracula background
VOICE = Path.home() / ".cache/lookahead-demo/voices/en_US-ljspeech-medium.onnx"
# (section id, length in seconds), in order; the ids match "## N." in NARRATION.md
SECTIONS: list[tuple[str, float]] = [
    ("problem", 20),
    ("profile", 40),
    ("top", 40),
    ("attack", 80),
    ("result", 40),
    ("next", 20),
]
LEAD, GAP_SENT, GAP_PARA, TAIL = 0.5, 0.25, 0.6, 0.4
# Seconds from a scene script's start until its first output reaches the
# screen (Python and Lookahead imports); subtracted from the reveal times.
IMPORT_LAG = 1.0


def run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
    print("+", " ".join(cmd)[:160], flush=True)
    return subprocess.run(cmd, check=True, text=True, **kw)  # type: ignore[call-overload,no-any-return]


# ------------------------------------------------------------------ narration


@dataclass
class Sentence:
    caption: str
    spoken: str
    para: int
    start: float = 0.0
    dur: float = 0.0
    wav: Path | None = None


@dataclass
class Section:
    sid: str
    length: float
    sentences: list[Sentence] = field(default_factory=list)
    para_starts: list[float] = field(default_factory=list)


def load_values() -> dict[str, tuple[str, float | None]]:
    """Placeholder values: key -> (display text, raw number)."""
    reg = json.loads((ROOT / "docs/reproduce/numbers.json").read_text())["numbers"]
    vals: dict[str, tuple[str, float | None]] = {
        k: (v["text"], v.get("raw") if isinstance(v.get("raw"), int | float) else None)
        for k, v in reg.items()
    }
    out = BUILD / "profile"
    if out.exists():
        shutil.rmtree(out)
    run(
        ["lookahead", "profile", "--projects-dir", FIXTURES, "--out", str(out)],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
    )
    p = json.loads((out / "profile.json").read_text())
    h, c = p["headline"], p["cache"]
    vals["profile.active_h"] = (f"{h['active_s'] / 3600:.2f}", h["active_s"] / 3600)
    vals["profile.tool_pct"] = (f"{h['pct_tool_active']:.1f}%", h["pct_tool_active"])
    vals["profile.breaks"] = (str(c["breaks"]), c["breaks"])
    vals["profile.break_tokens"] = (f"{c['missing_tokens']:,}", c["missing_tokens"])
    vals["profile.amdahl"] = (f"{h['amdahl']['s_max']:.2f}x", h["amdahl"]["s_max"])
    return vals


def fill(text: str, vals: dict[str, tuple[str, float | None]]) -> str:
    def sub(m: re.Match[str]) -> str:
        key, _, filt = m.group(1).partition("|")
        key, filt = key.strip(), filt.strip()
        if key not in vals:
            raise KeyError(f"NARRATION.md: unknown placeholder {key!r}")
        txt, raw = vals[key]
        if filt == "pct" and raw is not None:
            return f"{100 * raw:.1f}%"
        if filt == "millions" and raw is not None:
            return f"{raw / 1e6:.2f} million"
        if filt:
            raise ValueError(f"unknown filter {filt!r}")
        return txt

    text = re.sub(r"\{\{\s*([^}]+?)\s*\}\}\s*\[[^\]]*\]", lambda m: sub(m), text)
    text = re.sub(r"\{\{\s*([^}]+?)\s*\}\}", lambda m: sub(m), text)
    return text.replace("`", "").replace("  ", " ").strip()


SPOKEN = [
    (r"(\d[\d,]*(?:\.\d+)?)x\b", r"\1 times"),
    (r"(\d)%", r"\1 percent"),
    (r"\bREADME\b", "read-me"),
    (r"\bMCP\b", "M C P"),
    (r"\bEV\b", "E V"),
    (r"lookahead top", "lookahead top"),
    ("\u2013", " to "),
]


def speak(text: str) -> str:
    for a, b in SPOKEN:
        text = re.sub(a, b, text)
    return text


def split_sentences(par: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?:])\s+(?=[A-Z\"'(])", par) if s.strip()]


def paragraphs(block: str) -> list[list[str]]:
    """Blockquote paragraphs of a section; each list item is its own sentence."""
    paras: list[list[str]] = []
    cur: list[str] = []
    text = ""
    for line in block.splitlines():
        if not line.startswith(">"):
            continue
        body = line[1:].strip()
        if not body:
            if text:
                cur += split_sentences(text)
            if cur:
                paras.append(cur)
            cur, text = [], ""
        elif body.startswith(("- ", "1. ", "2. ", "3. ")):
            if text:
                cur += split_sentences(text)
            text = re.sub(r"^(- |\d\. )", "", body)
            cur.append(text)
            text = ""
        elif cur and not text and re.match(r"^[a-z]", body):  # a wrapped list item
            cur[-1] += " " + body
        else:
            text = f"{text} {body}".strip()
    if text:
        cur += split_sentences(text)
    if cur:
        paras.append(cur)
    return paras


def load_narration(vals: dict[str, tuple[str, float | None]]) -> list[Section]:
    src = (DEMO / "NARRATION.md").read_text().split("## 60-second cut")[0]
    blocks = re.split(r"\n## \d\. ", src)[1:]
    if len(blocks) != len(SECTIONS):
        raise ValueError(f"NARRATION.md has {len(blocks)} sections, expected {len(SECTIONS)}")
    out = []
    for (sid, length), block in zip(SECTIONS, blocks, strict=True):
        sec = Section(sid, length)
        for i, para in enumerate(paragraphs(block)):
            for s in para:
                cap = fill(s, vals)
                sec.sentences.append(Sentence(cap, speak(cap), i))
        out.append(sec)
    return out


def load_cut(vals: dict[str, tuple[str, float | None]]) -> list[tuple[str, float, float, str]]:
    """The 60-second cut: (section id, start, end, narration) per row of its table."""
    src = (DEMO / "NARRATION.md").read_text().split("## 60-second cut")[1]
    ids = {str(i + 1): sid for i, (sid, _) in enumerate(SECTIONS)}
    rows = []
    for m in re.finditer(r"^\| (\d) \| (\d):(\d\d)\u2013(\d):(\d\d) \| \"(.+)\" \|$", src, re.M):
        a = int(m.group(2)) * 60 + int(m.group(3))
        b = int(m.group(4)) * 60 + int(m.group(5))
        rows.append((ids[m.group(1)], float(a), float(b), fill(m.group(6), vals)))
    if not rows or rows[-1][2] != 60:
        raise ValueError("the 60-second cut table must end at 1:00")
    return rows


# ------------------------------------------------------------------ speech


def tts(text: str, voice: Path, scale: float) -> Path:
    d = BUILD / "tts"
    d.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{voice.name}|{scale:.3f}|{text}".encode()).hexdigest()[:16]
    out = d / f"{key}.wav"
    if not out.exists():
        subprocess.run(
            ["piper", "-m", str(voice), "--length-scale", f"{scale:.3f}", "-f", str(out)],
            input=text,
            text=True,
            check=True,
            capture_output=True,
        )
    return out


def wav_seconds(p: Path) -> float:
    with wave.open(str(p)) as w:
        return float(w.getnframes() / w.getframerate())


def layout(sents: list[Sentence], length: float, voice: Path) -> list[float]:
    """Speak and place ``sents`` inside ``length`` seconds; return paragraph start times."""
    scale = 1.0
    while True:
        for s in sents:
            s.wav = tts(s.spoken, voice, scale)
            s.dur = wav_seconds(s.wav)
        t, starts, last = LEAD, [], -1
        for s in sents:
            if s.para != last:
                if last >= 0:
                    t += GAP_PARA - GAP_SENT
                starts.append(t)
                last = s.para
            s.start = t
            t += s.dur + GAP_SENT
        end = t - GAP_SENT + TAIL
        if end <= length:
            return starts
        if scale <= 0.86:
            raise SystemExit(f"narration needs {end:.1f} s but the section is {length:.0f} s")
        scale = max(0.85, scale * length / end * 0.99)
        print(f"  narration {end:.1f} s > {length:.0f} s: length-scale {scale:.3f}")


def mix(sents: list[Sentence], length: float, out: Path) -> None:
    buf = np.zeros(round(length * SR), dtype=np.float32)
    for s in sents:
        assert s.wav is not None
        with wave.open(str(s.wav)) as w:
            if w.getframerate() != SR:
                raise ValueError(f"{s.wav}: expected {SR} Hz")
            a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
        i = round(s.start * SR)
        buf[i : i + len(a)] += a[: len(buf) - i]
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        peak = float(np.abs(buf).max()) or 1.0
        buf *= 0.89 * 32767 / peak  # about -1 dBFS of headroom
        w.writeframes(np.clip(buf, -32768, 32767).astype(np.int16).tobytes())


# ------------------------------------------------------------------ captions


def font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return ImageFont.load_default(size=size)


def wrap(text: str, f: ImageFont.FreeTypeFont | ImageFont.ImageFont, width: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if f.getlength(trial) <= width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    return [*lines, cur] if cur else lines


def caption_png(text: str, out: Path) -> None:
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if text:
        f = font(40)
        lines = wrap(text, f, 1500)
        lh = 52
        box_h = lh * len(lines) + 36
        box_w = int(max(f.getlength(x) for x in lines)) + 64
        x0, y0 = (W - box_w) // 2, TERM_H + (H - TERM_H - box_h) // 2
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((x0, y0, x0 + box_w, y0 + box_h), 14, fill=(0, 0, 0, 200))
        for i, line in enumerate(lines):
            lw = f.getlength(line)
            d.text(((W - lw) / 2, y0 + 18 + i * lh), line, font=f, fill=(255, 255, 255, 255))
    img.save(out)


def caption_chunks(s: Sentence) -> list[tuple[float, float, str]]:
    """Split a long sentence into caption chunks of at most two lines, timed by length."""
    f = font(40)
    lines = wrap(s.caption, f, 1500)
    chunks = [" ".join(lines[i : i + 2]) for i in range(0, len(lines), 2)]
    total = sum(len(c) for c in chunks)
    out, t = [], s.start
    for c in chunks:
        d = s.dur * len(c) / total
        out.append((t, t + d, c))
        t += d
    return out


def caption_track(events: list[tuple[float, float, str]], length: float, name: str) -> Path:
    """An ffmpeg concat list of caption PNGs covering [0, length]."""
    d = BUILD / "captions" / name
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    blank = d / "blank.png"
    caption_png("", blank)
    lines, t = ["ffconcat version 1.0"], 0.0
    for i, (a, b, text) in enumerate(sorted(events)):
        if a > t:
            lines += [f"file '{blank}'", f"duration {a - t:.3f}"]
        png = d / f"{i:03d}.png"
        caption_png(text, png)
        b = min(b + 0.15, length)  # hold the caption a moment after the voice stops
        lines += [f"file '{png}'", f"duration {b - a:.3f}"]
        t = b
    if t < length:
        lines += [f"file '{blank}'", f"duration {length - t:.3f}"]
    lines.append(f"file '{blank}'")  # the concat demuxer ignores the last duration
    lst = d / "list.txt"
    lst.write_text("\n".join(lines) + "\n")
    return lst


# ------------------------------------------------------------------ scenes


def tape(
    name: str, length: float, setup: list[str], visible: list[str], wait_prompt: bool = False
) -> Path:
    """Write and record a VHS tape; return the normalized section video.

    ``setup`` runs while recording is hidden (it contains absolute paths). With
    ``wait_prompt``, recording resumes only once the setup has finished and the
    clean ``$ `` prompt is back, however long the setup takes.
    """
    d = BUILD / "video"
    d.mkdir(parents=True, exist_ok=True)
    raw, out = d / f"{name}.raw.mp4", d / f"{name}.mp4"
    env_path = f"{ROOT / '.venv/bin'}:/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin"
    hidden = " && ".join([f"cd {ROOT}", f"export PATH={env_path} PS1='$ '", *setup, "clear"])
    t = [
        f'Output "{raw}"',
        'Set Shell "bash"',
        f"Set Width {W}",
        f"Set Height {TERM_H}",
        "Set FontSize 28",
        "Set Padding 48",
        f"Set Framerate {FPS}",
        "Set TypingSpeed 45ms",
        'Set Theme "Dracula"',
        'Env BASH_SILENCE_DEPRECATION_WARNING "1"',
        "Hide",
        f'Type@1ms "{hidden}"',
        "Enter",
        *(["Wait@120s /^\\$/", "Sleep 0.3s"] if wait_prompt else ["Sleep 1.5s"]),
        "Show",
        *visible,
    ]
    (d / f"{name}.tape").write_text("\n".join(t) + "\n")
    run(["vhs", str(d / f"{name}.tape")], cwd=ROOT, stdout=subprocess.DEVNULL)
    run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(raw),
            "-vf",
            f"fps={FPS},scale={W}:{TERM_H}:flags=lanczos,pad={W}:{H}:0:0:color={BG},format=yuv420p,"
            f"tpad=stop_mode=clone:stop_duration={length}",
            "-t",
            f"{length}",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "18",
            "-threads",
            "4",
            str(out),
        ]
    )
    return out


def scene_type(cmd: str) -> list[str]:
    """Hidden setup that starts a scene script (no visible typing)."""
    return [cmd]


def record(secs: list[Section], bundle: Path | None) -> dict[str, Path]:
    by = {s.sid: s for s in secs}
    py = str(ROOT / ".venv/bin/python")

    def sent_at(sid: str, i: int) -> float:
        return max(0.0, by[sid].sentences[i].start - IMPORT_LAG)

    def para_at(sid: str, i: int) -> float:
        return max(0.0, by[sid].para_starts[i] - IMPORT_LAG)

    def hold(sid: str) -> str:
        return f"Sleep {by[sid].length + 1:.0f}s"

    def card(sid: str, name: str, at: list[float]) -> Path:
        times = ",".join(f"{x:.2f}" for x in at)
        until = by[sid].length + 3
        cmd = f"({py} demo/scenes/card.py {name} --until {until:.0f} --at {times} &)"
        return tape(sid, by[sid].length, [cmd], [hold(sid)])

    v: dict[str, Path] = {}
    # The live-top scene goes first, on a quiet machine. Lookahead's EV gate stops
    # speculating while the 1-minute load average is above 70% of the CPUs
    # (``EvCosts.cpu_busy_threshold``), and recording raises the load.
    wait_for_quiet()
    live = BUILD / "live"
    agent = f"{py} demo/scenes/live_agent.py --work {live} --think 2.4"
    if bundle is not None:
        agent += f" --bundle {bundle}"
    v["top"] = tape(
        "top",
        by["top"].length,
        [
            f"rm -rf {live}",
            f"export LOOKAHEAD_HOME={live / 'home'}",
            f"({agent} > {BUILD / 'live.log'} 2>&1 &)",
            f"until [ -e {live / 'home/sessions/latest'} ]; do sleep 0.2; done",
        ],
        ["Sleep 0.5s", 'Type "lookahead top"', "Sleep 0.3s", "Enter", hold("top")],
        wait_prompt=True,
    )
    report_live(live)
    n1 = len(by["problem"].sentences)
    p0 = sent_at("problem", 0)
    v["problem"] = card(
        "problem",
        "problem",
        [0, p0, p0 + 2.5, sent_at("problem", min(1, n1 - 1)), sent_at("problem", min(2, n1 - 1))],
    )
    cmd = f"lookahead profile --projects-dir {FIXTURES} --out demo/build/profile-shown"
    v["profile"] = tape(
        "profile",
        by["profile"].length,
        [],
        ["Sleep 1s", f'Type "{cmd}"', "Sleep 0.5s", "Enter", hold("profile")],
    )
    at4 = ",".join(
        f"{k}={para_at('attack', i):.2f}" for k, i in (("naive", 2), ("policy", 3), ("table", 4))
    )
    v["attack"] = tape(
        "attack",
        by["attack"].length,
        [f"({py} demo/scenes/attack.py --work {BUILD / 'attack'} --at {at4} &)"],
        [hold("attack")],
    )
    r = [para_at("result", i) for i in range(3)]
    v["result"] = card("result", "result", [0, r[0], r[1], r[2], r[2]])
    n6 = len(by["next"].sentences)
    v["next"] = card("next", "next", [0] + [sent_at("next", i) for i in range(1, min(5, n6))])
    return v


def wait_for_quiet(target: float = 0.3, timeout_s: float = 600.0) -> None:
    """Wait until the 1-minute load average is below ``target`` of the CPUs."""
    ncpu = os.cpu_count() or 1
    end = time.monotonic() + timeout_s
    while (load := os.getloadavg()[0] / ncpu) > target and time.monotonic() < end:
        print(f"  waiting for a quiet machine: load {load:.2f} of {ncpu} CPUs", flush=True)
        time.sleep(15)


def report_live(live: Path) -> None:
    """Print what the live session did; warn if it issued no speculations."""
    files = sorted((live / "home/sessions").glob("*.metrics.json"))
    if not files:
        print("  WARNING: the live session wrote no metrics")
        return
    m = json.loads(files[-1].read_text())["metrics"]
    print(
        f"  live session: {m['real_calls']} calls, {m['speculations_issued']} speculations,"
        f" {m['hits']} hits"
    )
    if not m["speculations_issued"]:
        print("  WARNING: no speculations (machine busy?); re-run the build on a quieter machine")


# ------------------------------------------------------------------ assembly


def assemble(parts: list[Path], audio: Path, captions: Path, length: float, out: Path) -> None:
    lst = BUILD / f"{out.stem}.concat.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in parts))
    run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(lst),
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(captions),
            "-i",
            str(audio),
            "-filter_complex",
            f"[1:v]fps={FPS},format=rgba[c];[0:v][c]overlay=0:0:format=auto,format=yuv420p[v]",
            "-map",
            "[v]",
            "-map",
            "2:a",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-r",
            str(FPS),
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-ar",
            "48000",
            "-t",
            f"{length}",
            "-movflags",
            "+faststart",
            "-threads",
            "4",
            str(out),
        ]
    )


def clip(src: Path, a: float, b: float, out: Path) -> Path:
    run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{a:.3f}",
            "-i",
            str(src),
            "-t",
            f"{b - a:.3f}",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "18",
            "-r",
            str(FPS),
            "-threads",
            "4",
            str(out),
        ]
    )
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--voice", type=Path, default=VOICE)
    ap.add_argument(
        "--reuse-recordings",
        action="store_true",
        help="reuse demo/build/video/*.mp4 (narration and captions are rebuilt)",
    )
    args = ap.parse_args()
    for tool in ("vhs", "ffmpeg", "piper"):
        if shutil.which(tool) is None:
            raise SystemExit(f"{tool} is not on PATH (see demo/README.md)")
    if not args.voice.exists():
        raise SystemExit(f"voice model not found: {args.voice} (see demo/README.md)")
    BUILD.mkdir(parents=True, exist_ok=True)
    os.environ["PATH"] = f"{ROOT / '.venv/bin'}:{os.environ['PATH']}"

    vals = load_values()
    secs = load_narration(vals)
    for s in secs:
        s.para_starts = layout(s.sentences, s.length, args.voice)
        end = s.sentences[-1].start + s.sentences[-1].dur
        print(
            f"{s.sid:8s} {len(s.sentences):2d} sentences, speech ends {end:5.1f}/{s.length:.0f} s"
        )
    total = sum(s.length for s in secs)

    pred = json.loads((ROOT / "data/results/predict.json").read_text())
    bundle = ROOT / "data/models" / pred["provenance"]["bundle"]
    if args.reuse_recordings:
        videos = {s.sid: BUILD / "video" / f"{s.sid}.mp4" for s in secs}
    else:
        videos = record(secs, bundle if bundle.is_dir() else None)

    # full video
    offset, events, parts = 0.0, [], []
    for s in secs:
        for sent in s.sentences:
            events += [(a + offset, b + offset, c) for a, b, c in caption_chunks(sent)]
        mix(s.sentences, s.length, BUILD / f"{s.sid}.wav")
        parts.append(videos[s.sid])
        offset += s.length
    audio = BUILD / "narration.wav"
    run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            *[x for s in secs for x in ("-i", str(BUILD / f"{s.sid}.wav"))],
            "-filter_complex",
            f"concat=n={len(secs)}:v=0:a=1",
            str(audio),
        ]
    )
    assemble(parts, audio, caption_track(events, total, "full"), total, DEMO / "lookahead_demo.mp4")

    # 60-second cut
    offset, events, parts, wavs = 0.0, [], [], []
    for i, (sid, a, b, text) in enumerate(load_cut(vals)):
        seg = Section(f"cut{i}", b - a)
        seg.sentences = [Sentence(c, speak(c), 0) for c in split_sentences(text)]
        layout(seg.sentences, seg.length, args.voice)
        for sent in seg.sentences:
            events += [(x + offset, y + offset, c) for x, y, c in caption_chunks(sent)]
        mix(seg.sentences, seg.length, BUILD / f"{seg.sid}.wav")
        wavs.append(BUILD / f"{seg.sid}.wav")
        src = by_window(secs, sid, a, b)
        parts.append(clip(videos[sid], src[0], src[1], BUILD / "video" / f"{seg.sid}.mp4"))
        offset += seg.length
    audio = BUILD / "narration_60s.wav"
    run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            *[x for w in wavs for x in ("-i", str(w))],
            "-filter_complex",
            f"concat=n={len(wavs)}:v=0:a=1",
            str(audio),
        ]
    )
    assemble(
        parts, audio, caption_track(events, offset, "cut"), offset, DEMO / "lookahead_demo_60s.mp4"
    )
    for p in (DEMO / "lookahead_demo.mp4", DEMO / "lookahead_demo_60s.mp4"):
        print(f"wrote {p.relative_to(ROOT)} ({p.stat().st_size / 1e6:.1f} MB)")
    return 0


# Which part of each section's footage the 60-second cut shows (seconds into the section).
CUT_WINDOWS: dict[str, str] = {
    "problem": "start",  # the title and the loop
    "profile": "end",  # the finished summary panel
    "attack": "policy",  # the naive leak on screen, then the policy run
    "result": "start",  # the bars and the live table
}


def by_window(secs: list[Section], sid: str, a: float, b: float) -> tuple[float, float]:
    sec = next(s for s in secs if s.sid == sid)
    n = b - a
    where = CUT_WINDOWS.get(sid, "start")
    if where == "end":
        return sec.length - n - 1, sec.length - 1
    if where == "policy":
        t = sec.para_starts[3]
        return max(0.0, t - n / 2), max(0.0, t - n / 2) + n
    return 0.0, n


if __name__ == "__main__":
    sys.exit(main())
