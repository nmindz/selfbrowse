# Contributing

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
pytest            # browser tests need Google Chrome (or Chromium / Edge) installed; video tests need ffmpeg
```

The Presidio tests skip themselves unless you also run `pip install -e '.[presidio]'` and `python -m spacy download en_core_web_sm`.

Start with [docs/architecture.md](docs/architecture.md) for how the loop, the guardrails and the browser fit together.

Keep prompts and tool schemas small — they are sent on every step. If you change what the model sees, run `python benchmarks/step_tokens.py` and include the numbers in your PR.

Planned work and priorities live in [ROADMAP.md](ROADMAP.md). Pick an item, say so in an issue, and use its "Done when" line as the acceptance test. A feature that claims to save tokens or raise success needs a benchmark result to back it up.

Please follow the [code of conduct](CODE_OF_CONDUCT.md). Report security problems privately, as described in [SECURITY.md](SECURITY.md).

Maintainers: see [RELEASING.md](RELEASING.md) for how a version is published to PyPI.
