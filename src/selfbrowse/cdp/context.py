"""
Every tab of one browser, kept in step through browser-wide auto-attach.

New tabs (and cross-site frames) start paused; each is set up here (dialogs, navigation checks, the drag watcher,
the user agent) before it runs a single script, then let go.
"""
from __future__ import annotations

import threading
import uuid
from pathlib import Path
from typing import Any, Callable

from .connection import CDPError, Connection, Session
from .page import Page
from .video import Recorder

_DOCUMENTS = [{"urlPattern": "*", "resourceType": "Document", "requestStage": "Request"}]
_PAUSED = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}

DialogHandler = Callable[[dict[str, Any]], "tuple[bool, str | None]"]
NavCheck = Callable[[str], "tuple[str, str] | None"]


class Context:
    def __init__(self, conn: Connection, *, timeout: float = 15.0) -> None:
        self.conn = conn
        self.browser = Session(conn, None)
        self.timeout = timeout
        self.pages: list[Page] = []
        self.init_scripts: list[str] = []
        self.user_agent: dict[str, Any] | None = None
        self.nav_check: NavCheck | None = None
        self.on_refused: Callable[[str, str, str], None] | None = None
        self.on_dialog: DialogHandler | None = None
        self.on_page: Callable[[Page], None] | None = None
        self.video_dir: Path | None = None
        self.video_size: tuple[int, int] = (1280, 800)
        self.ffmpeg: str | None = None
        self.recorders: list[Recorder] = []
        self._by_session: dict[str, Page] = {}            # page and cross-site frame sessions -> their tab
        self._cond = threading.Condition()
        conn.on("Target.attachedToTarget", self._on_attached)
        conn.on("Target.detachedFromTarget", self._on_detached)
        conn.on("Target.targetInfoChanged", self._on_info)
        conn.on("Target.targetDestroyed", self._on_destroyed)
        conn.on("Page.javascriptDialogOpening", self._on_dialog)
        conn.on("Fetch.requestPaused", self._on_request)

    def start(self) -> None:
        """Attach to every tab there is and every one that opens later."""
        self.browser.send("Target.setDiscoverTargets", {"discover": True})
        self.browser.send("Target.setAutoAttach", _PAUSED)
        self.conn.flush()

    def open_pages(self) -> list[Page]:
        return [p for p in self.pages if not p.closed]

    def page_by_target(self, target_id: str) -> Page | None:
        return next((p for p in self.pages if p.target_id == target_id), None)

    def new_page(self, url: str = "about:blank") -> Page:
        target = self.browser.send("Target.createTarget", {"url": url})["targetId"]
        with self._cond:
            if not self._cond.wait_for(lambda: self.page_by_target(target) is not None, self.timeout):
                raise CDPError("The new tab did not come up in time.")
        return self.page_by_target(target)  # type: ignore[return-value]

    def refuse_navigations(self, check: NavCheck) -> None:
        enable = self.nav_check is None
        self.nav_check = check
        if enable:
            for page in self.open_pages():
                for s in page.all_sessions():
                    try:
                        s.send("Fetch.enable", {"patterns": _DOCUMENTS})
                    except CDPError:
                        pass

    # ── attach / detach (event thread) ─────────────────────────────────────────────
    def _on_attached(self, p: dict, parent: str | None) -> None:
        info, sid = p["targetInfo"], p["sessionId"]
        session = Session(self.conn, sid)
        kind = info.get("type")
        if kind == "page" and parent is None:
            with self._cond:                           # check-and-create as one step, so a double attach makes one Page
                known = self.page_by_target(info["targetId"]) is not None
                if not known:
                    page = Page(self, info["targetId"], session, info)
                    self.pages.append(page)
                    self._by_session[sid] = page
                    self._cond.notify_all()
            if known:
                return                                 # a second session to a tab we already manage
            self._setup(session, page_level=True)
            self._release(session)
            if not p.get("waitingForDebugger"):
                page.prime()
            if self.video_dir and self.ffmpeg:
                self._record(page)
            if self.on_page:
                self.on_page(page)
        elif kind == "iframe" and parent in self._by_session:
            page = self._by_session[parent]
            page.add_oopif(info["targetId"], session, info.get("parentFrameId"))
            self._by_session[sid] = page
            self._setup(session, page_level=False)
            self._release(session)
        else:                                          # workers, the browser's own UI: let them run, untouched
            self._release(session)
            try:
                Session(self.conn, parent).send("Target.detachFromTarget", {"sessionId": sid})
            except CDPError:
                pass

    def _setup(self, s: Session, *, page_level: bool) -> None:
        """Queue the set-up without waiting: a paused tab answers some of it only once it runs, and the browser
        handles a session's commands in order, so all of it is in place before the resume that follows."""
        post = self.conn.post
        post("Page.enable", None, s.id)
        if page_level:
            post("Page.setLifecycleEventsEnabled", {"enabled": True}, s.id)
        for source in self.init_scripts:
            post("Page.addScriptToEvaluateOnNewDocument", {"source": source}, s.id)
        if self.user_agent:
            post("Emulation.setUserAgentOverride", self.user_agent, s.id)
        if self.nav_check:
            post("Fetch.enable", {"patterns": _DOCUMENTS}, s.id)
        post("Target.setAutoAttach", _PAUSED, s.id)           # cross-site frames inside it

    def _release(self, s: Session) -> None:
        self.conn.post("Runtime.runIfWaitingForDebugger", None, s.id)

    def _record(self, page: Page) -> None:
        assert self.video_dir and self.ffmpeg
        try:
            self.recorders.append(Recorder(page.session, self.video_dir / f"{uuid.uuid4().hex}.webm", self.video_size, self.ffmpeg))
        except (CDPError, OSError):
            pass

    def _on_detached(self, p: dict, _parent: str | None) -> None:
        sid = p.get("sessionId", "")
        page = self._by_session.pop(sid, None)
        if page is not None:
            if page.session.id == sid:
                page.mark_closed()
            else:
                page.drop_session(sid)
        self.conn.drop_session(sid)

    def _on_info(self, p: dict, _s: str | None) -> None:
        info = p.get("targetInfo") or {}
        if (page := self.page_by_target(info.get("targetId", ""))) is not None:
            page.set_info(info)

    def _on_destroyed(self, p: dict, _s: str | None) -> None:
        if (page := self.page_by_target(p.get("targetId", ""))) is not None:
            page.mark_closed()

    # ── dialogs and navigation checks (event thread) ────────────────────────────────
    def _on_dialog(self, p: dict, sid: str | None) -> None:
        info = {"type": p.get("type", "alert"), "message": p.get("message", ""), "default": p.get("defaultPrompt", "")}

        def decide() -> None:                          # off the event thread: a guardrail may ask a person
            accept, text = self.on_dialog(info) if self.on_dialog else (info["type"] in ("alert", "beforeunload"), None)
            params: dict[str, Any] = {"accept": accept}
            if accept and info["type"] == "prompt":
                params["promptText"] = text if text is not None else info["default"]
            try:
                Session(self.conn, sid).send("Page.handleJavaScriptDialog", params)
            except CDPError:
                pass
        threading.Thread(target=decide, name="cdp-dialog", daemon=True).start()

    def _on_request(self, p: dict, sid: str | None) -> None:
        s = Session(self.conn, sid)
        url = (p.get("request") or {}).get("url", "")
        hit = None
        if self.nav_check and p.get("resourceType") == "Document":
            try:
                hit = self.nav_check(url)
            except Exception:
                hit = None
        try:
            if hit:
                page = self._by_session.get(sid or "")
                if page is not None and page.session.id == sid and p.get("frameId") == page.target_id and self.on_refused:
                    self.on_refused(hit[0], hit[1], url)   # a refused frame inside a page is not the agent's action
                s.send("Fetch.failRequest", {"requestId": p["requestId"], "errorReason": "Aborted"})
            else:
                s.send("Fetch.continueRequest", {"requestId": p["requestId"]})
        except CDPError:
            pass

    # ── shutdown ────────────────────────────────────────────────────────────────────
    def stop_recording(self) -> list[Path]:
        done = [r.stop() for r in self.recorders]
        self.recorders = []
        return [p for p in done if p]
