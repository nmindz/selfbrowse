"""Claude Desktop launcher for selfbrowse-mcp.

Claude Desktop passes the settings a person picks for this extension as environment
variables (see manifest.json). This turns them into selfbrowse-mcp flags and starts
the server over stdio. It adds no behaviour of its own.
"""
from __future__ import annotations

import os
import sys


def _get(name: str) -> str:
    """A setting's value, or "" when it was left empty or not substituted."""
    value = os.environ.get(name, "").strip()
    return "" if value.startswith("${") else value


def _on(name: str) -> bool:
    return _get(name).lower() in ("1", "true", "yes", "on")


def build_args() -> list[str]:
    args: list[str] = []
    model = _get("SB_MODEL")
    if model:
        args += ["--model", model]
    if _on("SB_PRIVATE"):
        # Start even without a model: exiting here only shows "Couldn't start" in Claude Desktop. The browse
        # tool itself answers that it needs a model, so the person reads the reason in the chat.
        if not model:
            print("warning: private mode is on but no model is set, so browse will refuse every task. "
                  "Set a model (for example ollama:qwen3.6) in the extension's settings.", file=sys.stderr)
        args += ["--modes", "task"]
    if _on("SB_PROTECT"):
        args += ["--redact-pii", "--watch-injection", "--block-risky"]
    for site in _get("SB_ALLOW").replace(" ", ",").split(","):
        if site:
            args += ["--allow-domain", site]
    if _on("SB_HEADED"):
        args.append("--headed")
    profile = _get("SB_PROFILE")
    if profile:
        args += ["--profile", profile]
    return args


def main() -> int:
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        if key in os.environ and not _get(key):
            del os.environ[key]                      # an empty setting must not hide a real key
    from selfbrowse.mcp_server import main as serve
    return serve(build_args())


if __name__ == "__main__":
    raise SystemExit(main())
