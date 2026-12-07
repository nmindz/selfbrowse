from __future__ import annotations

import copy
from pathlib import Path

import pytest

from selfbrowse.llm.base import LLMResponse
from selfbrowse.types import Usage

FIXTURES = Path(__file__).parent / "fixtures"


class ScriptedLLM:
    """Replays a fixed list of tool calls and records what it was shown."""

    model = "scripted"

    def __init__(self, script):
        self.script = list(script)
        self.seen = []

    def complete(self, *, system, messages, tools, max_tokens=2048):
        self.seen.append(copy.deepcopy(messages))     # a snapshot: the loop keeps mutating the list
        name, args = self.script.pop(0)
        if name == "__cut__":                          # a reply that hit the output limit
            return LLMResponse(content=[{"type": "text", "text": args}], stop_reason="max_tokens",
                               usage=Usage(input_tokens=100, output_tokens=2048, calls=1))
        if name == "__text__":                         # a plain-text reply, no tool call
            return LLMResponse(content=[{"type": "text", "text": args}], stop_reason="end_turn",
                               usage=Usage(input_tokens=100, output_tokens=10, calls=1))
        return LLMResponse(
            content=[{"type": "tool_use", "id": f"t{len(self.seen)}", "name": name, "input": args}],
            stop_reason="tool_use",
            usage=Usage(input_tokens=100, output_tokens=10, calls=1),
        )


@pytest.fixture(scope="session")
def site():
    """Serve the fixtures over http://127.0.0.1 (learned flows only apply to http(s) pages).
    ``site("form.html")`` returns the URL of a fixture."""
    import functools
    import threading
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(FIXTURES))
    handler.log_message = lambda *a, **k: None
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)    # Chrome keeps idle connections open
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield lambda name: f"http://127.0.0.1:{server.server_port}/{name}"
    server.shutdown()


@pytest.fixture(scope="session")
def shop_url(site):
    return site("shop.html")


def field_value(b, selector):
    """The value of a form field on the current page."""
    return b.page.evaluate("(s) => document.querySelector(s).value", selector)


def inner_text(b, selector):
    """The rendered text of an element on the current page."""
    return b.page.evaluate("(s) => document.querySelector(s).innerText", selector)


def wait_until(b, expression, timeout=5.0):
    """Poll a page expression until it is truthy."""
    import time

    deadline = time.monotonic() + timeout
    while not b.page.evaluate(expression):
        if time.monotonic() > deadline:
            raise AssertionError(f"never became true: {expression}")
        time.sleep(0.05)
