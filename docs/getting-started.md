# Get started

## Install

```bash
pip install selfbrowse             # uses the Google Chrome installed on this computer
```

To work on Selfbrowse itself, install from source:

```bash
git clone https://github.com/rinshadkk/selfbrowse && cd selfbrowse
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
```

Selfbrowse needs Google Chrome, Chromium or Microsoft Edge installed; it does not download a browser. `--record-video` also needs `ffmpeg` on the PATH.

Optional extras: `pip install -e '.[otel]'` (OpenTelemetry export), `pip install -e '.[mcp]'` (MCP server), `pip install -e '.[presidio]'` (name and personal-data masking; also run `python -m spacy download en_core_web_sm`), `pip install -e '.[bench]'` (token benchmark).

## Quick start

With Claude (set your key in your own shell; never paste it into a chat or commit it):

```bash
export ANTHROPIC_API_KEY=your-key-here
selfbrowse "Open news.ycombinator.com and tell me the title of the top story."
```

With a local, free model through Ollama (no key):

```bash
selfbrowse -m ollama:qwen3.6:latest "Open news.ycombinator.com and tell me the title of the top story."
```

Watch it work in a visible window:

```bash
selfbrowse --headed "Open news.ycombinator.com and tell me the title of the top story."
```

Each step prints as it runs. The last lines are the answer and a token summary.

If you cannot see the output, save it to a file and open that:

```bash
selfbrowse "your task" > result.txt 2>&1
```

## Safer by choice

A few protections are always on, such as web addresses only and no local or private addresses. The rest are one flag each. For a site you are signed in to:

```bash
selfbrowse --headed --allow-domain example.com --redact-pii --confirm-risky "..."
```

See [Safe browsing](safe-browsing.md) for what each flag does and what none of them covers.

## Python

```python
from selfbrowse import BrowseAgent

result = BrowseAgent("find the top story on Hacker News", llm="anthropic:claude-haiku-4-5").run()
print(result.output)
print(result.usage)        # input/output/cache tokens and number of model calls
```

`result` has `success`, `output`, `steps`, `usage`, `history` and `error`.

Fourteen runnable examples (local models, secrets, guardrails, name masking, hand-off, real Chrome, tracing, learning, and two that need no key) are in [examples/](https://github.com/rinshadkk/selfbrowse/blob/main/examples/README.md).
