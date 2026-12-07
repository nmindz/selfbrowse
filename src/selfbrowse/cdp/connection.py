"""
One websocket to a browser's DevTools endpoint, shared by every target through flat sessions.

A reader thread matches replies to waiting callers; events go to a second thread, in order, so a handler may
itself send commands and wait for their replies without stalling the socket.
"""
from __future__ import annotations

import itertools
import json
import queue
import threading
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any, Callable

from websockets.sync.client import connect

Handler = Callable[[dict, "str | None"], None]

# Replies that mean the document went away under the command: the caller may retry on the new one.
_GONE = ("Cannot find context with specified id", "Execution context was destroyed", "Inspected target navigated or closed",
         "No frame with given id", "Frame with the given id was not found")


class CDPError(RuntimeError):
    """The browser answered a command with an error, or the connection is gone."""


class ContextLost(CDPError):
    """The frame navigated or closed while the command ran; a retry runs on the new document."""


class CommandTimeout(CDPError):
    """No reply in time. A tab holds every command while a cross-site navigation is pending, so a slow site looks
    like this until its new document arrives."""


class Connection:
    def __init__(self, url: str, headers: "dict[str, str] | None" = None, open_timeout: float = 30.0,
                 command_timeout: float = 30.0) -> None:
        self._ws = connect(url, additional_headers=headers or None, open_timeout=open_timeout, max_size=None,
                           compression=None, legacy=True)
        self.command_timeout = command_timeout
        self._ids = itertools.count(1)
        self._pending: dict[int, Future] = {}
        self._handlers: dict[tuple[str, str | None], list[Handler]] = {}
        self._lock = threading.Lock()
        self._events: queue.Queue = queue.Queue()
        self._closed = threading.Event()
        threading.Thread(target=self._read, name="cdp-reader", daemon=True).start()
        threading.Thread(target=self._dispatch, name="cdp-events", daemon=True).start()

    @property
    def alive(self) -> bool:
        return not self._closed.is_set()

    def send(self, method: str, params: "dict[str, Any] | None" = None, session: str | None = None,
             timeout: float | None = None) -> dict[str, Any]:
        if self._closed.is_set():
            raise CDPError("The browser connection is closed.")
        msg_id = next(self._ids)
        fut: Future = Future()
        self._pending[msg_id] = fut
        msg: dict[str, Any] = {"id": msg_id, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        try:
            self._ws.send(json.dumps(msg))
        except Exception as exc:
            self._pending.pop(msg_id, None)
            raise CDPError(f"{method}: the browser connection is closed ({exc}).") from None
        try:
            return fut.result(timeout if timeout is not None else self.command_timeout)
        except FutureTimeout:
            self._pending.pop(msg_id, None)
            raise CommandTimeout(f"{method}: no reply from the browser in time.") from None


    def post(self, method: str, params: "dict[str, Any] | None" = None, session: str | None = None) -> None:
        """Send without waiting for the reply. The browser still runs a session's commands in order."""
        if self._closed.is_set():
            return
        msg: dict[str, Any] = {"id": next(self._ids), "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        try:
            self._ws.send(json.dumps(msg))
        except Exception:
            pass

    def on(self, method: str, handler: Handler, session: str | None = None) -> None:
        """Call ``handler(params, session_id)`` for each ``method`` event (of one session, or of all when None)."""
        with self._lock:
            self._handlers.setdefault((method, session), []).append(handler)

    def off(self, method: str, handler: Handler, session: str | None = None) -> None:
        with self._lock:
            found = self._handlers.get((method, session), [])
            if handler in found:
                found.remove(handler)

    def drop_session(self, session: str) -> None:
        """Forget every handler of a session that has detached."""
        with self._lock:
            for key in [k for k in self._handlers if k[1] == session]:
                del self._handlers[key]

    def flush(self, timeout: float = 10.0) -> None:
        """Wait until every event received so far has been handled."""
        if threading.current_thread().name == "cdp-events" or self._closed.is_set():
            return
        done = threading.Event()
        self._events.put(done)
        done.wait(timeout)

    def close(self) -> None:
        if self._closed.is_set():
            return
        try:
            self._ws.close()
        except Exception:
            pass
        self._shutdown()

    # ── threads ─────────────────────────────────────────────────────────────────────
    def _read(self) -> None:
        try:
            for raw in self._ws:
                msg = json.loads(raw)
                if "id" not in msg:
                    self._events.put(msg)
                    continue
                fut = self._pending.pop(msg["id"], None)
                if fut is None:
                    continue
                if "error" in msg:
                    text = str(msg["error"].get("message", msg["error"]))
                    data = msg["error"].get("data")
                    full = f"{text}: {data}" if data else text
                    fut.set_exception((ContextLost if any(g in full for g in _GONE) else CDPError)(full))
                else:
                    fut.set_result(msg.get("result") or {})
        except Exception:
            pass
        self._shutdown()

    def _shutdown(self) -> None:
        self._closed.set()
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(CDPError("The browser connection closed."))
        self._pending.clear()
        self._events.put(None)

    def _dispatch(self) -> None:
        while True:
            msg = self._events.get()
            if msg is None:
                return
            if isinstance(msg, threading.Event):
                msg.set()
                continue
            method, session = msg.get("method", ""), msg.get("sessionId")
            with self._lock:
                handlers = list(self._handlers.get((method, session), ())) + (
                    list(self._handlers.get((method, None), ())) if session else [])
            for handler in handlers:
                try:
                    handler(msg.get("params") or {}, session)
                except Exception:
                    pass                             # one broken handler must not stop the others


class Session:
    """Commands and events of one attached target (``id`` None is the browser itself)."""

    def __init__(self, conn: Connection, session_id: str | None) -> None:
        self.conn, self.id = conn, session_id

    def send(self, method: str, params: "dict[str, Any] | None" = None, timeout: float | None = None) -> dict[str, Any]:
        return self.conn.send(method, params, self.id, timeout)

    def on(self, method: str, handler: Handler) -> None:
        self.conn.on(method, handler, self.id)

    def off(self, method: str, handler: Handler) -> None:
        self.conn.off(method, handler, self.id)
