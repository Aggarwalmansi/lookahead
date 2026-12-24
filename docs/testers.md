# Help test Lookahead

Thank you for helping. You need about ten minutes. Nothing changes in your
projects or in Claude Code, and nothing is sent anywhere unless you send it.

**What we want to learn:** how much of an AI coding agent's time goes on running
tools, and so how much time guessing ahead could ever save. So far the answer
comes from one developer's sessions. Yours may look very different, and a result
that makes Lookahead look useless is just as helpful.

**You need** a Mac or Linux computer, Python 3.11 or newer,
[pipx](https://pipx.pypa.io/), and some past Claude Code sessions on that
computer. Have no Claude Code sessions? Do only step 4.

## 1. Install it and make your report

```bash
pipx install lookahead-agent
lookahead profile
```

This reads the session logs Claude Code already keeps on your computer. It writes
a report to `~/.lookahead/` and works without a network connection. To look at it:

```bash
lookahead report --open
```

You can ignore its suggestions about hooks and the gateway. They are not part of
this test.

## 2. Make the summary you can share

Download [this short script](https://raw.githubusercontent.com/Aggarwalmansi/lookahead/main/scripts/tester_summary.py)
(right-click, save as `tester_summary.py`). Please read it before you run it. Then,
in the folder where you saved it:

```bash
python3 tester_summary.py
```

It prints a short summary and sends nothing.

| In the summary | Not in it |
| --- | --- |
| Lookahead's version, Mac or Linux | Your name, projects, folders or file names |
| Number of sessions and total active hours | Prompts, code, commands or replies |
| Share of time on thinking and on tools | Dates, session ids, models, tokens or spending |
| Counts and times for general tool types, such as "read file" | Names of your own or your company's tools |

If you use Claude Code for work, check that you are allowed to share this.

## 3. Send it back

Reply to the person who invited you with the summary, or just the parts you are happy
to share, and short answers to these:

1. What kind of work do you mostly use Claude Code for?
2. Do you approve most commands by hand, or let them run? Waiting for your approval
   gets counted as tool time, so this changes how we read your numbers.
3. Did anything in the report surprise you or look wrong?
4. Where did you get stuck, or what was unclear?

Please don't post your summary in a public GitHub issue.

## 4. Try to trick it

Open the [showcase page](https://aggarwalmansi.github.io/lookahead/showcase/#try) and
type commands that should never run early. If one gets "Would run early" and you
think it shouldn't, please
[report it privately](https://github.com/Aggarwalmansi/lookahead/blob/main/SECURITY.md).

## What happens to your numbers

- They are used to describe how agents spend time, in this project's public results,
  paper and competition entries.
- Testers are never named. Each person is a label such as "tester A".
- All results are counted, including the ones that make Lookahead look bad.
- To take your numbers out, just ask. Copies already published can't be recalled.

## Remove it

```bash
pipx uninstall lookahead-agent
```

Then delete the `.lookahead` folder in your home folder. Your Claude Code logs are
not touched.
