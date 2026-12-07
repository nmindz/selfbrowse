"""
Trusted mouse and keyboard input through the ``Input`` domain: the events reach the page exactly as a person's
would (``isTrusted`` is true), at viewport coordinates, through every frame.
"""
from __future__ import annotations

import sys
import time
from typing import Any

from .connection import Session

# key name -> (code, windows key code, text)
_NAMED: dict[str, tuple[str, int, str]] = {
    "Enter": ("Enter", 13, "\r"), "Tab": ("Tab", 9, ""), "Backspace": ("Backspace", 8, ""), "Delete": ("Delete", 46, ""),
    "Escape": ("Escape", 27, ""), " ": ("Space", 32, " "), "Insert": ("Insert", 45, ""),
    "ArrowLeft": ("ArrowLeft", 37, ""), "ArrowUp": ("ArrowUp", 38, ""), "ArrowRight": ("ArrowRight", 39, ""),
    "ArrowDown": ("ArrowDown", 40, ""), "Home": ("Home", 36, ""), "End": ("End", 35, ""),
    "PageUp": ("PageUp", 33, ""), "PageDown": ("PageDown", 34, ""),
    "Shift": ("ShiftLeft", 16, ""), "Control": ("ControlLeft", 17, ""), "Alt": ("AltLeft", 18, ""), "Meta": ("MetaLeft", 91, ""),
    **{f"F{i}": (f"F{i}", 111 + i, "") for i in range(1, 13)},
}
_MODIFIER_BITS = {"Alt": 1, "Control": 2, "Meta": 4, "Shift": 8}
_MOD_ORDER = ["Shift", "Control", "Alt", "Meta"]
# US layout punctuation: char -> (code, key code, shifted)
_PUNCT: dict[str, tuple[str, int, bool]] = {}
for _plain, _shifted, _code, _kc in (
    ("`", "~", "Backquote", 192), ("-", "_", "Minus", 189), ("=", "+", "Equal", 187), ("[", "{", "BracketLeft", 219),
    ("]", "}", "BracketRight", 221), ("\\", "|", "Backslash", 220), (";", ":", "Semicolon", 186), ("'", '"', "Quote", 222),
    (",", "<", "Comma", 188), (".", ">", "Period", 190), ("/", "?", "Slash", 191),
):
    _PUNCT[_plain], _PUNCT[_shifted] = (_code, _kc, False), (_code, _kc, True)
for _d, _s in zip("0123456789", ")!@#$%^&*("):
    _PUNCT[_s] = (f"Digit{_d}", 48 + int(_d), True)

# On macOS a synthesized key event runs no editing command by itself; these are the ones a Mac keyboard would run.
_MAC_COMMANDS = {
    "Backspace": "deleteBackward", "Delete": "deleteForward", "Enter": "insertNewline", "Shift+Enter": "insertNewline",
    "ArrowLeft": "moveLeft", "ArrowRight": "moveRight", "ArrowUp": "moveUp", "ArrowDown": "moveDown",
    "Shift+ArrowLeft": "moveLeftAndModifySelection", "Shift+ArrowRight": "moveRightAndModifySelection",
    "Shift+ArrowUp": "moveUpAndModifySelection", "Shift+ArrowDown": "moveDownAndModifySelection",
    "Meta+ArrowLeft": "moveToLeftEndOfLine", "Meta+ArrowRight": "moveToRightEndOfLine",
    "Alt+ArrowLeft": "moveWordLeft", "Alt+ArrowRight": "moveWordRight",
    "Alt+Backspace": "deleteWordBackward", "Meta+Backspace": "deleteToBeginningOfLine",
    "Meta+KeyA": "selectAll", "Meta+KeyC": "copy", "Meta+KeyX": "cut", "Meta+KeyV": "paste",
    "Meta+KeyZ": "undo", "Shift+Meta+KeyZ": "redo",
}


def describe_key(key: str, shift: bool = False) -> dict[str, Any]:
    """CDP fields for one key: ``{"key", "code", "windowsVirtualKeyCode", "text"}``."""
    if key in _NAMED:
        code, kc, text = _NAMED[key]
        return {"key": key, "code": code, "windowsVirtualKeyCode": kc, "text": text}
    if len(key) == 1 and key.isascii() and key.isalpha():
        up = key.upper()
        ch = up if shift else key.lower()
        return {"key": ch, "code": f"Key{up}", "windowsVirtualKeyCode": ord(up), "text": ch}
    if len(key) == 1 and key.isdigit() and key.isascii():
        return {"key": key, "code": f"Digit{key}", "windowsVirtualKeyCode": ord(key), "text": key}
    if key in _PUNCT:
        code, kc, _ = _PUNCT[key]
        return {"key": key, "code": code, "windowsVirtualKeyCode": kc, "text": key}
    raise ValueError(f"Unknown key {key!r}.")


class Keyboard:
    def __init__(self, session: Session) -> None:
        self._s = session
        self._modifiers = 0

    def down(self, key: str, commands: "list[str] | None" = None) -> None:
        d = describe_key(key, shift=bool(self._modifiers & 8))
        if key in _MODIFIER_BITS:
            self._modifiers |= _MODIFIER_BITS[key]
        text = d.pop("text")
        if self._modifiers & ~8:                     # Ctrl/Alt/Meta chords type nothing
            text = ""
        params: dict[str, Any] = {"type": "keyDown" if text else "rawKeyDown", "modifiers": self._modifiers, **d,
                                  "location": 1 if key in _MODIFIER_BITS else 0}
        if text:
            params.update(text=text, unmodifiedText=text)
        if commands:
            params["commands"] = commands
        self._s.send("Input.dispatchKeyEvent", params)

    def up(self, key: str) -> None:
        d = describe_key(key, shift=bool(self._modifiers & 8))
        d.pop("text")
        if key in _MODIFIER_BITS:
            self._modifiers &= ~_MODIFIER_BITS[key]
        self._s.send("Input.dispatchKeyEvent", {"type": "keyUp", "modifiers": self._modifiers, **d,
                                                "location": 1 if key in _MODIFIER_BITS else 0})

    def press(self, combo: str) -> None:
        """A key or a chord such as ``Control+A``, ``Shift+Tab``, ``Meta+ArrowLeft``."""
        parts = [p for p in combo.split("+") if p] if len(combo) > 1 else [combo]
        if combo.endswith("++"):
            parts.append("+")
        *mods, key = parts
        mods.sort(key=lambda m: _MOD_ORDER.index(m) if m in _MOD_ORDER else len(_MOD_ORDER))
        for m in mods:
            self.down(m)
        shortcut = "+".join(mods + [f"Key{key.upper()}" if len(key) == 1 and key.isascii() and key.isalpha() else key])
        commands = [_MAC_COMMANDS[shortcut]] if sys.platform == "darwin" and shortcut in _MAC_COMMANDS else None
        self.down(key, commands)
        self.up(key)
        for m in reversed(mods):
            self.up(m)

    def type(self, text: str) -> None:
        """Type ``text`` key by key; characters with no key on a US keyboard are inserted as text."""
        for ch in text:
            if ch == "\n":
                self.press("Enter")
                continue
            if ch not in _NAMED and ch not in _PUNCT and not (ch.isascii() and ch.isalnum()):
                self.insert_text(ch)
                continue
            shifted = ch.isupper() or (ch in _PUNCT and _PUNCT[ch][2])
            if shifted:
                self.down("Shift")
            self.down(ch)
            self.up(ch)
            if shifted:
                self.up("Shift")

    def insert_text(self, text: str) -> None:
        self._s.send("Input.insertText", {"text": text})


class Mouse:
    def __init__(self, session: Session) -> None:
        self._s = session
        self.x = self.y = 0.0
        self._buttons = 0
        self._drag_data: Any = None                    # set while an HTML5 drag is under way: moves become drag events
        self._entered = False

    def _event(self, kind: str, x: float, y: float, **extra: Any) -> None:
        self._s.send("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "buttons": self._buttons, **extra})

    def move(self, x: float, y: float, steps: int = 1) -> None:
        sx, sy = self.x, self.y
        for i in range(1, max(1, steps) + 1):
            px, py = sx + (x - sx) * i / max(1, steps), sy + (y - sy) * i / max(1, steps)
            self.x, self.y = px, py
            if self._drag_data is not None:
                kind = "dragOver" if self._entered else "dragEnter"
                self._entered = True
                self._s.send("Input.dispatchDragEvent", {"type": kind, "x": px, "y": py, "data": self._drag_data})
            else:
                self._event("mouseMoved", px, py, button="left" if self._buttons & 1 else "none")

    def down(self, button: str = "left") -> None:
        self._buttons |= 1 if button == "left" else 2 if button == "right" else 4
        self._event("mousePressed", self.x, self.y, button=button, clickCount=1)

    def up(self, button: str = "left") -> None:
        if self._drag_data is not None:
            self._s.send("Input.dispatchDragEvent", {"type": "drop", "x": self.x, "y": self.y, "data": self._drag_data})
            self._drag_data, self._entered = None, False
        self._buttons &= ~(1 if button == "left" else 2 if button == "right" else 4)
        self._event("mouseReleased", self.x, self.y, button=button, clickCount=1)

    def click(self, x: float, y: float) -> None:
        self.move(x, y)
        self.down()
        self.up()

    def wheel(self, dx: float, dy: float) -> None:
        self._event("mouseWheel", self.x, self.y, deltaX=dx, deltaY=dy)

    def drag_start(self, x: float, y: float) -> None:
        """Press here and move a little; if the page starts an HTML5 drag, later moves become drag events."""
        self._s.send("Input.setInterceptDrags", {"enabled": True})
        found: list[Any] = []

        def grab(params: dict, _session: Any) -> None:
            found.append(params.get("data"))
        self._s.on("Input.dragIntercepted", grab)
        try:
            self.move(x, y)
            self.down()
            self.move(x + 8, y + 8, steps=3)
            deadline = time.monotonic() + 0.3
            while not found and time.monotonic() < deadline:
                time.sleep(0.02)
        finally:
            self._s.off("Input.dragIntercepted", grab)
            self._s.send("Input.setInterceptDrags", {"enabled": False})
        if found:
            self._drag_data, self._entered = found[-1], False
