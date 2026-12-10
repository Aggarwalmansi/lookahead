"""Prompt templates of the reference agent (adapted from mini-swe-agent
``config/mini_textbased.yaml``; MIT, see ``NOTICE.md``).

Placeholders use ``str.format``; literal braces are doubled.
"""

from __future__ import annotations

import platform
import re

from lookahead.engine.executor import normalize_test_output

ACTION_FENCE = "mswea_bash_command"
SUBMIT_SENTINEL = "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"
MAX_OBSERVATION_CHARS = 10_000

SYSTEM = f"""You are a helpful assistant that can interact with a computer.

Your response must contain exactly ONE bash code block with ONE command (or commands connected with && or ||).
Include a THOUGHT section before your command where you explain your reasoning process.
Format your response as shown in <format_example>.

<format_example>
Your reasoning and analysis here. Explain why you want to perform the action.

```{ACTION_FENCE}
your_command_here
```
</format_example>

Failure to follow these rules will cause your response to be rejected."""

_INSTANCE = """Please solve this issue: {task}

You can execute bash commands and edit files to implement the necessary changes.

## Recommended Workflow

This workflow should be done step-by-step so that you can iterate on your changes and any possible problems.

1. Analyze the codebase by finding and reading relevant files
2. Create a script to reproduce the issue
3. Edit the source code to resolve the issue
4. Verify your fix works by running your script again
5. Test edge cases to ensure your fix is robust
6. Submit your changes and finish your work by issuing the following command: `echo {sentinel}`.
   Do not combine it with any other command. <important>After this command, you cannot continue working on this task.</important>

## Important Rules

1. Every response must contain exactly one action
2. The action must be enclosed in triple backticks
3. Directory or environment variable changes are not persistent. Every action is executed in a new subshell.
   However, you can prefix any action with `MY_ENV_VAR=MY_VALUE cd /path/to/working/dir && ...` or write/load environment variables from files

<system_information>
{system} {release} {machine}
</system_information>

## Formatting your response

Here is an example of a correct response:

<example_response>
THOUGHT: I need to understand the structure of the repository first. Let me check what files are in the current directory to get a better understanding of the codebase.

```{fence}
ls -la
```
</example_response>

## Useful command examples

### Create a new file:

```{fence}
cat <<'EOF' > newfile.py
import numpy as np
hello = "world"
print(hello)
EOF
```

### Edit files with sed:
{sed_note}
```{fence}
# Replace all occurrences
sed -i 's/old_string/new_string/g' filename.py

# Replace only first occurrence
sed -i 's/old_string/new_string/' filename.py

# Replace first occurrence on line 1
sed -i '1s/old_string/new_string/' filename.py

# Replace all occurrences in lines 1-10
sed -i '1,10s/old_string/new_string/g' filename.py
```

### View file content:

```{fence}
# View specific lines with numbers
nl -ba filename.py | sed -n '10,20p'
```

### Any other command you want to run

```{fence}
anything
```"""

_DARWIN_SED = """<important>
You are on MacOS. For all the below examples, you need to use `sed -i ''` instead of `sed -i`.
</important>
"""

FORMAT_ERROR = f"""Format error:

<error>
{{error}}
</error>

Here is general guidance on how to format your response:

Please always provide EXACTLY ONE action in triple backticks, found {{n}} actions.

Please format your action in triple backticks as shown in <response_example>.

<response_example>
Here are some thoughts about why you want to perform the action.

```{ACTION_FENCE}
<action>
```
</response_example>

If you have completed your assignment, please consult the first message about how to
submit your solution (you will not be able to continue working on this task after that)."""

TRUNCATED = """The output of your last command was too long.
Please try a different command that produces less output.
If you're looking at a file you can try use head, tail or sed to view a smaller number of lines selectively.
If you're using grep or find and it produced too much output, you can use a more selective search pattern.
If you really need to see something from the full command's output, you can redirect output to a file and then search in that file."""

_ACTION_RE = re.compile(rf"```{ACTION_FENCE}\s*\n(.*?)\n```", re.DOTALL)
#: ``ls -l`` modification times ("Dec  8 14:03", "Dec  8  2025").
_LS_TIME = re.compile(
    r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}\s+(?:\d{1,2}:\d\d|\d{4})\b"
)


def instance(
    task: str, system: str | None = None, release: str | None = None, machine: str | None = None
) -> str:
    u = platform.uname()
    system = system or u.system
    return _INSTANCE.format(
        task=task,
        sentinel=SUBMIT_SENTINEL,
        system=system,
        release=release or u.release,
        machine=machine or u.machine,
        fence=ACTION_FENCE,
        sed_note=_DARWIN_SED if system == "Darwin" else "",
    )


def parse_actions(text: str) -> list[str]:
    return [m.strip() for m in _ACTION_RE.findall(text)]


def first_action_only(text: str) -> str:
    """``text`` cut right after its first complete action block, as a stop
    sequence would cut it (ADR 0023, day 13). Small models plan a whole task
    in one reply, many fenced actions at once. Upstream rejects that, so they
    never act. Text with no complete action block is returned unchanged."""
    m = _ACTION_RE.search(text)
    return text if m is None else text[: m.end()]


#: Default reprs carry memory addresses ("<X object at 0x10f3a2b50>"), new on every run.
_ADDRESS = re.compile(r"(\bat 0x)[0-9a-fA-F]+\b")


def normalise_output(text: str) -> str:
    """Mask fields that differ between two runs of the same command on the
    same files: durations, random seeds, sandbox roots, ``ls -l`` times,
    object addresses in reprs.
    Without this a replayed prompt could not equal the recorded one."""
    return normalize_test_output(_ADDRESS.sub(r"\1<addr>", _LS_TIME.sub("<mtime>", text)))


def observation(returncode: int | None, output: str) -> str:
    out = normalise_output(output)
    rc = "timeout" if returncode is None else str(returncode)
    head = ""
    if returncode is None:
        head = "<exception>The command timed out and was killed.</exception>\n"
    if len(out) < MAX_OBSERVATION_CHARS:
        return f"{head}<returncode>{rc}</returncode>\n<output>\n{out}</output>"
    elided = len(out) - MAX_OBSERVATION_CHARS
    return (
        f"{head}<returncode>{rc}</returncode>\n<warning>\n{TRUNCATED}\n</warning>"
        f"<output_head>\n{out[:5000]}\n</output_head>\n"
        f"<elided_chars>\n{elided} characters elided\n</elided_chars>\n"
        f"<output_tail>\n{out[-5000:]}\n</output_tail>"
    )


def is_submission(returncode: int | None, output: str) -> bool:
    lines = output.lstrip().splitlines()
    return bool(lines) and lines[0].strip() == SUBMIT_SENTINEL and returncode == 0
