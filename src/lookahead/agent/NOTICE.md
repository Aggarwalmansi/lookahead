# Third-party notice: mini-swe-agent

`prompts.py` and the control flow of `loop.py` are adapted from
[mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent) 2.4.6
(`minisweagent/agents/default.py`, `environments/local.py`,
`config/mini_textbased.yaml`), used under the MIT License:

```
MIT License

Copyright (c) 2025 Kilian A. Lieret and Carlos E. Jimenez

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

Changes from the original:
- no jinja2, litellm or pydantic; the templates are `str.format` strings;
- observations are normalised (durations, seeds, `ls -l` times), so a
  replayed prompt is byte-identical to the recorded one;
- actions execute through the Lookahead engine;
- the trajectory is written as LTF.
