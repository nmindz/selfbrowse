"""Addresses on this computer or a private network are closed unless the person allows them."""
import socket

import pytest

from selfbrowse import Browser, BrowseAgent
from selfbrowse import guardrails as gr
from tests.conftest import ScriptedLLM

DONE = ("done", {"success": True, "answer": "ok"})


@pytest.mark.parametrize("host", [
    "localhost", "localhost.", "app.localhost", "printer.local", "metadata.google.internal", "router", "127.0.0.1",
    "127.1", "2130706433", "0x7f000001", "0.0.0.0", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254",
    "100.64.0.1", "::1", "fe80::1", "fd00::1", "::ffff:127.0.0.1",
])
def test_local_hosts(host):
    assert gr.is_local_host(host)


def answers(*ips):
    return lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0)) for ip in ips]


@pytest.mark.parametrize("ips,local", [
    (["93.184.216.34"], False), (["127.0.0.1"], True), (["93.184.216.34", "192.168.0.2"], True),
    (["198.18.0.7"], False),                                   # a proxy that answers every name with a stand-in
])
def test_a_name_is_judged_by_where_it_points(monkeypatch, ips, local):
    monkeypatch.setattr(socket, "getaddrinfo", answers(*ips))
    assert gr.is_local_host("looks-public.example.com") is local


def test_public_addresses_and_unknown_names_are_left_alone(monkeypatch):
    assert not gr.is_local_host("93.184.216.34") and not gr.is_local_host("2606:4700::1111")

    def nothing(*a, **k):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", nothing)
    assert not gr.is_local_host("nowhere.example.com")


def test_the_hosts_a_task_names():
    task = "Test localhost:3000, http://192.168.1.10/admin and [::1]:8080 (mail me@corp.example)."
    assert gr.hosts_in_text(task) == ["localhost", "192.168.1.10", "::1"]
    assert gr.hosts_in_text("Run it (localhost:3000). Then [127.0.0.1].") == ["localhost", "127.0.0.1"]


def test_the_guard_and_what_it_allows():
    guard = gr.PublicOnly()
    assert "private network" in guard.check_url("http://169.254.169.254/latest/meta-data").reason
    assert guard.check_url("about:blank") is None and guard.check_url("file:///etc/hosts") is None
    assert gr.PublicOnly(["127.0.0.1"]).check_url("http://127.0.0.1:8000/") is None
    assert gr.PublicOnly(["127.0.0.1"]).check_url("http://localhost:8000/") is not None


def guards_of(**kw):
    kw.setdefault("task", "t")
    agent = BrowseAgent(llm=ScriptedLLM([DONE]), **kw)
    return [g for g in agent.guards.items if isinstance(g, gr.PublicOnly)]


def test_the_agent_adds_it_by_default():
    assert guards_of()[0].allow == []
    assert guards_of(task="open localhost:3000")[0].allow == ["localhost"]
    assert guards_of(guardrails=[gr.AllowedDomains(["10.0.0.5"])])[0].allow == ["10.0.0.5"]
    assert guards_of(allow_local=True) == []


@pytest.mark.browser
@pytest.mark.parametrize("task,kw,opened", [
    ("look around", {}, False),
    ("open http://127.0.0.1 and look", {}, True),
    ("look around", {"allow_local": True}, True),
])
def test_goto_a_local_address(site, tmp_path, task, kw, opened):
    with Browser() as b:
        res = BrowseAgent(task, llm=ScriptedLLM([("goto", {"url": site("shop.html")}), DONE]), browser=b,
                          home=tmp_path, learn=False, **kw).run()
        assert ("127.0.0.1" in b.url) is opened
    assert res.history[0].result.startswith("opened" if opened else "Blocked")


@pytest.mark.browser
def test_a_link_to_a_local_address_is_not_requested(site, tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from tests.test_browser_tools import ref_of

    class Public(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("content-type", "text/html")
            self.end_headers()
            self.wfile.write(f'<a href="{site("shop.html")}">Admin</a>'.encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Public)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # the browser resolves public.example.com to the stand-in server; the guardrails still see a public name
    port = server.server_address[1]
    with Browser(args=[f"--host-resolver-rules=MAP public.example.com 127.0.0.1:{port}"]) as b:
        b.goto(f"http://public.example.com:{port}/")
        ref = ref_of(b.snapshot().text, "Admin")
        res = BrowseAgent("follow the link", llm=ScriptedLLM([("click", {"ref": ref}), DONE]), browser=b,
                          home=tmp_path, learn=False).run()
        assert "127.0.0.1" not in b.url
    assert res.history[0].result.startswith("Blocked")
