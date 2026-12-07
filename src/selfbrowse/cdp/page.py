"""
A tab and its frames.

Scripts run in an isolated world of each frame, created on demand with ``Page.createIsolatedWorld``: the page's
own scripts cannot see or tamper with them, and ``Runtime.enable`` (whose side effects bot checks look for) is
never sent. Frames in another process (cross-site iframes) are separate sessions, found through auto-attach.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from typing import TYPE_CHECKING, Any, Callable

from .connection import CDPError, CommandTimeout, ContextLost, Session
from .input import Keyboard, Mouse

if TYPE_CHECKING:
    from .context import Context

_FUNCTION = re.compile(r"^\s*(async\s+)?(\(|function\b|[A-Za-z_$][\w$]*\s*=>)")


def _script(script: str, arg: Any) -> str:
    return f"({script})({json.dumps(arg)})" if _FUNCTION.match(script) else script


def _js_error(details: dict[str, Any]) -> str:
    exc = details.get("exception") or {}
    return str(exc.get("description") or details.get("text") or "script error").split("\n")[0]


class Frame:
    def __init__(self, page: "Page", session: Session, frame_id: str, parent: "Frame | None") -> None:
        self.page, self.session, self.id, self.parent = page, session, frame_id, parent
        self.world: int | None = None

    def _context(self, timeout: float | None = None) -> int:
        if self.world is None:
            res = self.session.send("Page.createIsolatedWorld", {"frameId": self.id, "worldName": "selfbrowse"}, timeout)
            self.world = res["executionContextId"]
        return self.world

    def _run(self, expression: str, by_value: bool, timeout: float | None) -> dict[str, Any]:
        for attempt in range(2):
            try:
                res = self.session.send("Runtime.evaluate", {"expression": expression, "contextId": self._context(timeout),
                                                             "returnByValue": by_value, "awaitPromise": True}, timeout)
            except ContextLost:
                self.world = None                    # the frame navigated: the next try gets a world in the new document
                if attempt:
                    raise
                continue
            except CommandTimeout:
                self.world = None                    # held for a navigation: the world it targeted may not survive it
                raise
            if "exceptionDetails" in res:
                raise CDPError(f"script error: {_js_error(res['exceptionDetails'])}")
            return res.get("result") or {}
        raise ContextLost("the frame kept navigating")

    def evaluate(self, script: str, arg: Any = None, timeout: float | None = None) -> Any:
        """Run a function source (called with ``arg``) or an expression; returns its JSON-able result."""
        return self._run(_script(script, arg), True, timeout).get("value")

    def object_id(self, expression: str) -> str | None:
        """A remote handle to the DOM node an expression returns (for commands that take an element)."""
        return self._run(expression, False, None).get("objectId")

    def _session_root(self) -> "Frame":
        f = self
        while f.parent is not None and f.parent.session is self.session:
            f = f.parent
        return f

    def content_origin(self) -> tuple[float, float]:
        """Top-left of this frame's content on the tab's viewport."""
        found = self.box()
        return (found[1], found[2]) if found else (0.0, 0.0)

    def box(self) -> "tuple[dict[str, float], float, float] | None":
        """The iframe element's border box and the top-left of its content, both on the tab's viewport."""
        if self.parent is None:
            return None
        owner = self.parent.session
        node = owner.send("DOM.getFrameOwner", {"frameId": self.id})
        model = owner.send("DOM.getBoxModel", {"backendNodeId": node["backendNodeId"]})["model"]
        root = self.parent._session_root()            # box models are relative to their own process's top frame
        ox, oy = root.content_origin() if root.parent is not None else (0.0, 0.0)
        xs, ys = model["border"][0::2], model["border"][1::2]
        box = {"x": min(xs) + ox, "y": min(ys) + oy, "width": max(xs) - min(xs), "height": max(ys) - min(ys)}
        return box, model["content"][0] + ox, model["content"][1] + oy


class Page:
    def __init__(self, ctx: "Context", target_id: str, session: Session, info: dict[str, Any]) -> None:
        self.ctx, self.target_id, self.session = ctx, target_id, session
        self.url: str = info.get("url", "")
        self._title: str = info.get("title", "")
        self.opener_id: str | None = info.get("openerId")
        self.closed = False
        self.mouse, self.keyboard = Mouse(session), Keyboard(session)
        self.main_frame = Frame(self, session, target_id, None)
        self._frames: dict[str, Frame] = {target_id: self.main_frame}
        self._oopifs: dict[str, tuple[Session, str | None]] = {}   # frame id -> (its session, parent frame id)
        self._cond = threading.Condition()
        self._loader: str | None = None
        self._dcl: set[str] = set()
        self._navigating = False
        for method, handler in (("Page.frameNavigated", self._on_navigated), ("Page.navigatedWithinDocument", self._on_same_doc),
                                ("Page.lifecycleEvent", self._on_lifecycle), ("Page.frameStartedNavigating", self._on_started),
                                ("Page.frameStoppedLoading", self._on_stopped), ("Page.frameDetached", self._on_detached),
                                ("Page.domContentEventFired", self._on_dcl)):
            session.on(method, handler)

    def __repr__(self) -> str:
        return f"<Page {self.url!r}{' closed' if self.closed else ''}>"

    # ── lifecycle bookkeeping (event thread) ────────────────────────────────────────
    def prime(self) -> None:
        """Take the current document as loaded (a tab that was open before we attached)."""
        try:
            frame = self.session.send("Page.getFrameTree")["frameTree"]["frame"]
        except CDPError:
            return
        with self._cond:
            self.url = frame.get("url", self.url)
            if self._loader is None:
                self._loader = frame.get("loaderId")
                if self._loader:
                    self._dcl.add(self._loader)

    def _on_started(self, p: dict, _s: Any) -> None:
        if p.get("frameId") == self.target_id and "ameDocument" not in str(p.get("navigationType", "")):
            with self._cond:
                self._navigating = True

    def _on_navigated(self, p: dict, _s: Any) -> None:
        frame = p.get("frame") or {}
        if (known := self._frames.get(frame.get("id", ""))) is not None:
            known.world = None
        if frame.get("parentId") or frame.get("id") != self.target_id:
            return
        with self._cond:
            self.url, self._loader, self._navigating = frame.get("url", self.url), frame.get("loaderId"), False
            if p.get("type") == "BackForwardCacheRestore" and self._loader:
                self._dcl.add(self._loader)          # a page restored from the cache does not load again
            self._cond.notify_all()

    def _on_same_doc(self, p: dict, _s: Any) -> None:
        if p.get("frameId") == self.target_id:
            with self._cond:
                self.url = p.get("url", self.url)
                self._cond.notify_all()

    def _on_lifecycle(self, p: dict, _s: Any) -> None:
        if p.get("frameId") == self.target_id and p.get("name") == "DOMContentLoaded" and p.get("loaderId"):
            with self._cond:
                self._dcl.add(p["loaderId"])
                self._cond.notify_all()

    def _on_dcl(self, _p: dict, _s: Any) -> None:
        with self._cond:
            if self._loader:
                self._dcl.add(self._loader)
            self._cond.notify_all()

    def _on_stopped(self, p: dict, _s: Any) -> None:
        if p.get("frameId") == self.target_id:
            with self._cond:
                self._navigating = False             # a navigation that was cancelled never commits
                self._cond.notify_all()

    def _on_detached(self, p: dict, _s: Any) -> None:
        self._frames.pop(p.get("frameId", ""), None)

    def add_oopif(self, frame_id: str, session: Session, parent_id: str | None) -> None:
        self._oopifs[frame_id] = (session, parent_id)
        self._frames.pop(frame_id, None)              # the same frame now lives in its own process
        session.on("Page.frameNavigated", self._on_navigated)
        session.on("Page.frameDetached", self._on_detached)

    def drop_session(self, session_id: str) -> None:
        for fid, (s, _) in list(self._oopifs.items()):
            if s.id == session_id:
                del self._oopifs[fid]
                self._frames.pop(fid, None)

    def mark_closed(self) -> None:
        with self._cond:
            self.closed = True
            self._cond.notify_all()

    def set_info(self, info: dict[str, Any]) -> None:
        self._title = info.get("title", self._title)
        self.opener_id = info.get("openerId", self.opener_id)
        if info.get("url"):
            self.url = info["url"]

    # ── waiting ─────────────────────────────────────────────────────────────────────
    def _wait(self, done: Callable[[], bool], timeout: float) -> bool:
        with self._cond:
            return self._cond.wait_for(lambda: self.closed or done(), timeout)

    def wait_for_load(self, timeout: float) -> bool:
        """Until the current document has reached DOMContentLoaded (and no navigation is half-way)."""
        return self._wait(lambda: not self._navigating and (self._loader is None or self._loader in self._dcl), timeout)

    def wait_for_timeout(self, ms: float) -> None:
        time.sleep(max(0.0, ms) / 1000)

    # ── navigation ──────────────────────────────────────────────────────────────────
    def goto(self, url: str, timeout: float | None = None) -> None:
        timeout = timeout if timeout is not None else self.ctx.timeout
        before = self._loader
        res = self.session.send("Page.navigate", {"url": url}, timeout=timeout)
        if res.get("errorText"):
            raise CDPError(f"{res['errorText']} at {url}")
        loader = res.get("loaderId")
        if not loader or res.get("isDownload"):
            return
        if not self._wait(lambda: loader in self._dcl or (self._loader not in (None, before, loader)
                                                          and self._loader in self._dcl and not self._navigating), timeout):
            raise CDPError(f"Timed out after {timeout:g}s waiting for {url} to load.")

    def _wait_new_document(self, before: tuple[str | None, str], timeout: float) -> None:
        self._wait(lambda: not self._navigating and ((self._loader != before[0] and self._loader in self._dcl)
                                                     or (self._loader == before[0] and self.url != before[1])), timeout)

    def reload(self, timeout: float | None = None) -> None:
        before = (self._loader, "\0")
        self.session.send("Page.reload", {})
        self._wait_new_document(before, timeout if timeout is not None else self.ctx.timeout)

    def go_back(self, timeout: float | None = None) -> bool:
        """False if there is no earlier page."""
        hist = self.session.send("Page.getNavigationHistory")
        i = hist.get("currentIndex", 0)
        if i <= 0:
            return False
        before = (self._loader, self.url)
        self.session.send("Page.navigateToHistoryEntry", {"entryId": hist["entries"][i - 1]["id"]})
        self._wait_new_document(before, timeout if timeout is not None else self.ctx.timeout)
        return True

    # ── content ─────────────────────────────────────────────────────────────────────
    def evaluate(self, script: str, arg: Any = None, timeout: float | None = None) -> Any:
        return self.main_frame.evaluate(script, arg, timeout)

    def title(self) -> str:
        try:
            return str(self.main_frame.evaluate("document.title", timeout=5) or "")
        except CDPError:
            return self._title

    def frames(self) -> list[Frame]:
        """Every frame, the main one first, in document order (cross-process frames included)."""
        out: list[Frame] = []

        def walk(session: Session, node: dict[str, Any], parent: Frame | None) -> None:
            fid = node["frame"]["id"]
            frame = self._frames.get(fid)
            if frame is None or frame.session is not session:
                frame = self._frames[fid] = Frame(self, session, fid, parent)
            frame.parent = parent
            out.append(frame)
            for child in node.get("childFrames", []):
                if child["frame"]["id"] not in self._oopifs:
                    walk(session, child, frame)
            for cid, (csession, pid) in list(self._oopifs.items()):
                if pid == fid:
                    try:
                        walk(csession, csession.send("Page.getFrameTree")["frameTree"], frame)
                    except CDPError:
                        pass

        walk(self.session, self.session.send("Page.getFrameTree")["frameTree"], None)
        return out

    def screenshot(self, quality: int = 60, timeout: float = 30.0) -> bytes:
        res = self.session.send("Page.captureScreenshot", {"format": "jpeg", "quality": quality}, timeout=timeout)
        return base64.b64decode(res["data"])

    def bring_to_front(self) -> None:
        self.session.send("Page.bringToFront")

    def opener(self) -> "Page | None":
        return self.ctx.page_by_target(self.opener_id) if self.opener_id else None

    def is_closed(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.ctx.browser.send("Target.closeTarget", {"targetId": self.target_id})
        self._wait(lambda: False, 5.0)

    def all_sessions(self) -> list[Session]:
        return [self.session] + [s for s, _ in self._oopifs.values()]

    def new_session(self) -> Session:
        """A second, independent session to this tab, for a consumer with its own screencast or event subscriptions.
        Release it with :meth:`end_session`."""
        sid = self.ctx.browser.send("Target.attachToTarget", {"targetId": self.target_id, "flatten": True})["sessionId"]
        return Session(self.ctx.conn, sid)

    def end_session(self, session: Session) -> None:
        try:
            self.ctx.browser.send("Target.detachFromTarget", {"sessionId": session.id})
        except CDPError:
            pass
        self.ctx.conn.drop_session(session.id or "")
