"""Record a tab to WebM: the browser's screencast frames, paced to a steady frame rate and encoded by ffmpeg."""
from __future__ import annotations

import base64
import queue
import shutil
import subprocess
import threading
from pathlib import Path

from .connection import CDPError, Session

FPS = 25


def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


class Recorder:
    def __init__(self, session: Session, path: Path, size: tuple[int, int], ffmpeg: str) -> None:
        self.session, self.path = session, path
        w, h = size
        cmd = [ffmpeg, "-loglevel", "error", "-y", "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(FPS), "-i", "pipe:0",
               "-vf", f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w // 2 * 2}:{h // 2 * 2}:(ow-iw)/2:(oh-ih)/2",
               "-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "1M", "-crf", "8", "-pix_fmt", "yuv420p",
               str(path)]
        self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._frames: queue.Queue = queue.Queue()
        self._last: bytes | None = None
        self._last_ts: float | None = None
        self._writer = threading.Thread(target=self._write, name="video-writer", daemon=True)
        self._writer.start()
        session.on("Page.screencastFrame", self._on_frame)
        session.send("Page.startScreencast", {"format": "jpeg", "quality": 90, "maxWidth": w, "maxHeight": h, "everyNthFrame": 1})

    def _on_frame(self, params: dict, _session: object) -> None:
        try:                                        # without an ack the browser stops sending frames
            self.session.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]})
        except CDPError:
            pass
        jpeg = base64.b64decode(params["data"])
        ts = float((params.get("metadata") or {}).get("timestamp") or 0)
        if self._last is not None and self._last_ts is not None:
            repeat = max(1, round((ts - self._last_ts) * FPS))
            self._frames.put((self._last, min(repeat, FPS * 60)))
        self._last, self._last_ts = jpeg, ts

    def _write(self) -> None:
        while (item := self._frames.get()) is not None:
            jpeg, count = item
            try:
                for _ in range(count):
                    self._proc.stdin.write(jpeg)
            except (BrokenPipeError, ValueError):
                return

    def stop(self) -> Path | None:
        """Finish the file; None if nothing was recorded."""
        self.session.off("Page.screencastFrame", self._on_frame)
        try:
            self.session.send("Page.stopScreencast", timeout=2)
        except CDPError:
            pass                                    # the tab may already be gone
        if self._last is not None:
            self._frames.put((self._last, 1))
        self._frames.put(None)
        self._writer.join(10)
        try:
            self._proc.stdin.close()
        except OSError:
            pass
        try:
            self._proc.wait(30)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait()
        return self.path if self._proc.returncode == 0 and self.path.exists() and self.path.stat().st_size else None
