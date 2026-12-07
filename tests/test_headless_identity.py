"""A headless browser calls itself Chrome, not HeadlessChrome, and shows a page none of the usual automation tells.
The brand headers and the brand list pages read must survive the renaming: a browser that calls itself Chrome but
sends none of them contradicts itself."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from selfbrowse import Browser
from tests.test_browser_tools import ref_of

pytestmark = pytest.mark.browser

SEEN = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/favicon.ico":
            SEEN.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
        self.send_response(200)
        self.send_header("content-type", "text/html")
        self.end_headers()
        self.wfile.write(b'<title>t</title><a href="/second" target="_blank">open</a>')

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    s = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    SEEN.clear()
    yield f"http://127.0.0.1:{s.server_address[1]}"
    s.shutdown()
    s.server_close()


BRANDS = "() => navigator.userAgentData.brands.map(b => b.brand)"


def test_headless_keeps_the_brand_headers(server):
    with Browser() as b:
        assert len(b._ctx.open_pages()) == 1 and b.page.url == "about:blank"      # nothing left behind
        b.goto(server + "/first")
        path, headers = SEEN[0]
        assert "HeadlessChrome" not in headers["user-agent"]
        assert "Chrom" in headers["sec-ch-ua"] and "Headless" not in headers["sec-ch-ua"]
        assert headers["sec-ch-ua-platform"].strip('"')
        brands = b.page.evaluate(BRANDS)
        assert brands and not any("Headless" in name for name in brands)
        assert b.page.evaluate("history.length") <= 2                              # the page itself, after about:blank


def test_a_new_tab_has_the_same_brands(server):
    with Browser() as b:
        b.goto(server + "/first")
        first = b.page.evaluate(BRANDS)
        b.click_ref(ref_of(b.snapshot().text, "open"))
        assert b.page.url.endswith("/second")                                      # the new tab is followed
        b.page.reload()                                                            # a tab's own first request may race
        assert SEEN[-1][0] == "/second" and "sec-ch-ua" in SEEN[-1][1]
        assert b.page.evaluate(BRANDS) == first


def test_the_page_sees_no_automation(server):
    with Browser(viewport=(1100, 700)) as b:
        b.goto(server + "/first")
        webdriver, inner, screen = b.page.evaluate(
            "[navigator.webdriver, [innerWidth, innerHeight], [screen.width, screen.height]]")
        assert webdriver is False
        assert inner == [1100, 700]                                                # sized by the window, not emulated
        assert screen[0] >= inner[0] and screen[1] >= inner[1]


def test_the_identity_probe_leaves_no_video(server, tmp_path):
    with Browser(record_video_dir=tmp_path) as b:
        b.goto(server + "/first")
    assert len(b.video_paths()) == 1 and len(list(tmp_path.glob("*.webm"))) == 1
