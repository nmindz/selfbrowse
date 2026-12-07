"""A site that never answers must not hang or crash a run: Chrome holds every DevTools command for a tab while a
cross-site navigation is pending, so the page list says the page is still loading instead."""
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from selfbrowse import Browser
from tests.test_browser_tools import ref_of

pytestmark = pytest.mark.browser


@pytest.fixture
def hanging_site():
    """The start page is on 127.0.0.1; its link leads to the same server as localhost (another site), which never
    answers within the test."""
    port: list[int] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/hang":
                time.sleep(30)
            body = f'<a href="http://localhost:{port[0]}/hang">Slow site</a>'.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port.append(srv.server_port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/"
    srv.shutdown()


def test_a_page_that_never_answers_is_reported_not_raised(hanging_site):
    with Browser(timeout_ms=2000) as b:
        b.goto(hanging_site)
        b.click_ref(ref_of(b.snapshot().text, "Slow site"))
        started = time.monotonic()
        snap = b.snapshot()
        assert time.monotonic() - started < 12                     # bounded by the browser's own timeout
        assert "still loading" in snap.text and snap.elements == []
        assert b.visible_text() == ""
