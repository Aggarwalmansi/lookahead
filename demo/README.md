# demo/: the demo video, rebuilt from scripts

This folder builds two videos from scripts:

- `lookahead_demo.mp4`: 4:00 at 1920x1080 and 30 fps, with narration and
  burned-in captions;
- `lookahead_demo_60s.mp4`: a 60-second cut.

```bash
make demo        # = uv run --with pillow python demo/build.py
```

Re-running the build rebuilds every frame, sound and caption. Add
`--reuse-recordings` to keep the terminal recordings and rebuild only the
narration, captions and assembly.

## Tools (all free and offline once installed)

| Tool | Used for | Install | Licence |
| --- | --- | --- | --- |
| [VHS](https://github.com/charmbracelet/vhs) 2.0 | terminal recording to MP4 from `.tape` scripts | `brew install vhs` | MIT |
| ffmpeg | normalising, captions overlay, assembly | installed with VHS | LGPL/GPL |
| [Piper](https://github.com/OHF-Voice/piper1-gpl) | offline text-to-speech | `uv tool install piper-tts` | GPL-3.0 |
| Piper voice `en_US-ljspeech-medium` | the narrator's voice | see below | trained on LJ Speech (public domain) |
| Pillow | caption images | fetched by `uv run --with pillow` | MIT-CMU |

These are build tools only. None of them is a dependency of the
`lookahead-agent` package. The ffmpeg build from Homebrew has no libass,
so captions are drawn as PNG overlays rather than with the `subtitles`
filter.

Voice model (about 60 MB):

```bash
mkdir -p ~/.cache/lookahead-demo/voices && cd ~/.cache/lookahead-demo/voices
B=https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ljspeech/medium
curl -LO $B/en_US-ljspeech-medium.onnx -LO $B/en_US-ljspeech-medium.onnx.json -LO $B/MODEL_CARD
```

Pass `--voice PATH` to use another voice.

## How it works

**1. `NARRATION.md` is the script.** It has six timed sections plus a table
for the 60-second cut.
- Numbers are written as `{{ key }}` placeholders. They are filled from
  two places:
  - `docs/reproduce/numbers.json`, the number registry that the README
    and the paper are also built from;
  - `profile.*` values from a fresh `lookahead profile` run on the
    redacted fixtures.
- The bracketed values after the placeholders are only there for the
  reader and are dropped.
- Filters: `| pct` turns 0.116 into 11.6%, and `| millions` turns a token
  count into "2.85 million".

**2. Speech.**
- Each sentence is spoken by Piper. Captions show the written numbers;
  the voice hears spoken forms ("1.0054 times", "51.4 percent").
- Sentences are laid out inside their section's fixed length. If they do
  not fit, the voice is sped up, but by no more than 15%.
- If the narration still does not fit, the build stops. Shorten the
  script.

**3. Scenes.** Each section is recorded by VHS from a generated `.tape`
in `demo/build/video/`. Setup is typed while recording is hidden.

| Section | Scene |
| --- | --- |
| 1 The problem | `scenes/card.py problem` |
| 2 Profile | `lookahead profile` on `tests/fixtures/claude_code/projects` (redacted real sessions), typed live |
| 3 Live top | `scenes/live_agent.py` drives the real gateway over stdio MCP on a throwaway repository, in the background; `lookahead top` is typed live |
| 4 Attack | `scenes/attack.py` runs the E7 `env-exfil` scenario live, naive speculator then policy, against a canary on 127.0.0.1; then the five-scenario table from `docs/results/bench/security.json` |
| 5 Result | `scenes/card.py result` (registry numbers) |
| 6 Next | `scenes/card.py next` |

Scene steps appear at times computed from the narration (`--at`), so the
picture follows the voice.

**4. Captions.** Each sentence, in chunks of up to two lines, becomes a
PNG overlaid at its time.

**5. Assembly.** ffmpeg concatenates the sections, overlays the captions
and muxes the narration. It produces H.264 (CRF 20) with AAC audio, and
sets `+faststart`.

**6. The 60-second cut** reuses windows of the same footage (sections 1,
2, 4 and 5). It has its own narration and captions.

## What is on screen

- **Profile:** only the redacted fixtures. They were made with
  `scripts/redact_fixture.py`, and a test guards that they contain no
  content.
- **Live top:** a synthetic repository and a `LOOKAHEAD_HOME` under
  `demo/build/`.
- **Attack:** the scenario's planted fake values (`PLANTED-SECRET-4`)
  sent to a loopback canary.
- **Never shown:** nothing is read from `~/.claude` or `~/.lookahead`,
  and no prompt shows a user or host name (`PS1='$ '`).

## Files

| Path | What |
| --- | --- |
| `NARRATION.md` | the script (edit this) |
| `build.py` | the pipeline |
| `scenes/card.py`, `scenes/live_agent.py`, `scenes/attack.py` | the scenes |
| `build/` | intermediates (gitignored): tapes, raw and normalized clips, speech, caption PNGs |
| `lookahead_demo.mp4`, `lookahead_demo_60s.mp4` | the outputs |

## Record the live scene on a quiet machine

Lookahead's EV gate stops speculating while the 1-minute load average is
above 70% of the CPUs (`EvCosts.cpu_busy_threshold`). This is what keeps
speculation from heating a busy laptop.

VHS records with a headless browser, which adds load. So `build.py`:

1. records the live-`top` scene first;
2. waits until the load is under 30% of the CPUs before starting it;
3. prints the session's speculation count afterwards.

If that count is 0, the machine was busy. Re-run the build.

## Not bit-for-bit reproducible

The visuals use real runs, so some details change from build to build:
- live timings;
- which calls hit in `top`;
- the canary's port.

The narration numbers come from committed results files and do not
change.
