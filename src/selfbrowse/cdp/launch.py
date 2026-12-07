"""
Start an installed Chrome (or Chromium / Edge) as a plain process, the way a person would, and find its
DevTools endpoint. No WebDriver and no automation switches: ``--enable-automation`` is never passed, so the
browser shows no automation banner and ``navigator.webdriver`` stays false.
"""
from __future__ import annotations

import atexit
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

_POSIX = os.name == "posix"

_MAC_APPS = {
    "chrome": ["Google Chrome.app/Contents/MacOS/Google Chrome"],
    "chromium": ["Chromium.app/Contents/MacOS/Chromium"],
    "msedge": ["Microsoft Edge.app/Contents/MacOS/Microsoft Edge"],
}
_LINUX_NAMES = {
    "chrome": ["google-chrome", "google-chrome-stable", "/opt/google/chrome/chrome"],
    "chromium": ["chromium", "chromium-browser", "/snap/bin/chromium"],
    "msedge": ["microsoft-edge", "microsoft-edge-stable", "/opt/microsoft/msedge/msedge"],
}
_WIN_PATHS = {
    "chrome": [r"Google\Chrome\Application\chrome.exe"],
    "chromium": [r"Chromium\Application\chrome.exe"],
    "msedge": [r"Microsoft\Edge\Application\msedge.exe"],
}
CHANNELS = tuple(_MAC_APPS)


class LaunchError(RuntimeError):
    pass


def _candidates(channel: str) -> list[str]:
    if sys.platform == "darwin":
        roots = ["/Applications", str(Path.home() / "Applications")]
        return [str(Path(r) / app) for r in roots for app in _MAC_APPS[channel]]
    if sys.platform == "win32":
        roots = [os.environ.get(v, "") for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        return [str(Path(r) / p) for r in roots if r for p in _WIN_PATHS[channel]]
    return [shutil.which(n) or n for n in _LINUX_NAMES[channel]]


def find_browser(channel: str | None = None) -> str:
    """Path of an installed browser: the channel asked for, else Chrome, then Chromium, then Edge."""
    if channel and channel not in CHANNELS:
        raise LaunchError(f"Unknown channel {channel!r}. Choose from: {', '.join(CHANNELS)}.")
    for name in [channel] if channel else list(CHANNELS):
        for path in _candidates(name):
            if path and os.path.isfile(path) and os.access(path, os.X_OK):
                return path
    wanted = channel or "Google Chrome, Chromium or Microsoft Edge"
    raise LaunchError(f"Could not find {wanted}. Install Google Chrome, or pass executable_path= (CLI: --executable).")


def chrome_args(*, user_data_dir: Path, headless: bool, window: tuple[int, int], extra: list[str]) -> list[str]:
    w, h = window
    args = [
        "--remote-debugging-port=0",                 # the browser picks a free port and writes it to DevToolsActivePort
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--no-service-autorun",
        "--no-pings",
        "--homepage=about:blank",
        "--password-store=basic",
        "--disable-breakpad",
        "--disable-session-crashed-bubble",
        "--disable-search-engine-choice-screen",
        # a debugging port alone makes Chrome report navigator.webdriver = true; this keeps it false
        "--disable-blink-features=AutomationControlled",
        "--test-type",                               # hides the "unsupported command-line flag" bar the line above brings
        f"--window-size={w},{h}",
    ]
    if sys.platform == "darwin":
        args.append("--use-mock-keychain")           # a fresh profile would otherwise ask for the login keychain
    if sys.platform.startswith("linux"):
        args.append("--disable-dev-shm-usage")
        if os.geteuid() == 0:
            args.append("--no-sandbox")              # Chrome refuses to start as root with its sandbox on
    if headless:
        # a headless screen defaults to 800x600, smaller than the window: a contradiction bot checks look for
        args += ["--headless=new", f"--screen-info={{{max(w, 1920)}x{max(h, 1080)}}}"]
    return args + [a for a in extra if a not in args]


@dataclass(eq=False)
class Launched:
    process: subprocess.Popen
    ws_url: str
    user_data_dir: Path
    temp_dir: Path | None = None                     # removed on stop: the throwaway profile and the browser's log
    log_path: Path | None = None
    stopped: bool = field(default=False, init=False)
    started: float = field(default_factory=time.time)  # Chrome's scratch files from before this are not ours to sweep
    watcher: subprocess.Popen | None = None          # ends Chrome's process group if this process dies without stop()


# Runs beside Chrome. Its stdin is a pipe only this process writes to: the pipe closes when this process exits by any
# means (even SIGKILL, which skips atexit), and then the watcher ends Chrome's whole process group, helpers included,
# and removes the run's temp folder.
_WATCHER = """
import os, shutil, signal, sys, time
group, folder = int(sys.argv[1]), sys.argv[2]
sys.stdin.buffer.read()
def gone():
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return True
    return False
for sig in (signal.SIGTERM, signal.SIGKILL):
    if gone():
        break
    try:
        os.killpg(group, sig)
    except ProcessLookupError:
        break
    for _ in range(30):
        if gone():
            break
        time.sleep(0.1)
shutil.rmtree(folder, ignore_errors=True)
"""


def launch(executable: str, *, headless: bool, user_data_dir: Path | None, window: tuple[int, int],
           extra_args: list[str], timeout: float = 30.0) -> Launched:
    temp_dir = Path(tempfile.mkdtemp(prefix="selfbrowse-"))
    profile = user_data_dir or temp_dir / "profile"
    profile.mkdir(parents=True, exist_ok=True)
    port_file = profile / "DevToolsActivePort"
    port_file.unlink(missing_ok=True)                # a stale one from an earlier run points at a dead port
    log_path = temp_dir / "browser.log"
    scratch = temp_dir / "tmp"                       # Linux Chrome writes its scratch files to TMPDIR: keep them in here
    scratch.mkdir()
    env = dict(os.environ)
    # Chrome puts a Unix socket at TMPDIR/org.chromium.Chromium.XXXXXX/SingletonSocket and will not start if that path
    # passes the 108-byte socket limit; with a very deep temp folder it keeps its own default instead.
    if len(str(scratch)) + len("/org.chromium.Chromium.XXXXXX/SingletonSocket") < 100:
        env.update(TMPDIR=str(scratch), TMP=str(scratch), TEMP=str(scratch))
    cmd = [executable, *chrome_args(user_data_dir=profile, headless=headless, window=window, extra=extra_args), "about:blank"]
    with open(log_path, "wb") as log:
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
                                    start_new_session=_POSIX)   # its own process group, so stop() reaches the helpers
        except OSError as exc:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise LaunchError(f"Could not start {executable}: {exc}") from None
    launched = Launched(proc, "", profile, temp_dir, log_path)
    if _POSIX:
        launched.watcher = subprocess.Popen([sys.executable, "-c", _WATCHER, str(proc.pid), str(temp_dir)],
                                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                            start_new_session=True)
    _LIVE.add(launched)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = _tail(log_path)
            stop(launched)
            hint = (" The profile folder may already be open in another Chrome window." if user_data_dir else "")
            raise LaunchError(f"The browser exited at start (code {proc.returncode}).{hint}" + (f" Its log ends: {tail}" if tail else ""))
        try:
            lines = port_file.read_text().split()
        except OSError:
            lines = []
        if len(lines) >= 2:
            launched.ws_url = f"ws://127.0.0.1:{lines[0]}{lines[1]}"
            return launched
        time.sleep(0.05)
    proc.terminate()
    stop(launched)
    raise LaunchError(f"The browser did not open its DevTools port within {timeout:g}s.")


def stop(launched: Launched, timeout: float = 5.0, graceful: bool = True) -> None:
    """Make sure the process is gone, then remove the throwaway profile."""
    if launched.stopped:
        return
    launched.stopped = True
    _LIVE.discard(launched)
    proc = launched.process
    if proc.poll() is None:
        try:
            proc.wait(timeout if graceful else 0.01)  # after Browser.close it usually exits on its own
        except subprocess.TimeoutExpired:
            _signal_group(proc, hard=False)
            try:
                proc.wait(timeout)
            except subprocess.TimeoutExpired:
                _signal_group(proc, hard=True)
                proc.wait(timeout)
    _signal_group(proc, hard=True)                   # helpers that outlived the main process
    if launched.watcher is not None:
        launched.watcher.kill()                      # Chrome is gone: the watcher has nothing left to do
        launched.watcher.wait()
        launched.watcher.stdin.close()
    if launched.temp_dir:
        shutil.rmtree(launched.temp_dir, ignore_errors=True)
    if (system_temp := _darwin_temp_dir()) is not None:
        sweep_chrome_scratch(system_temp, since=launched.started - 2)   # a headed window writes some at once


def _signal_group(proc: subprocess.Popen, *, hard: bool) -> None:
    """Signal Chrome and every helper it started (its process group on POSIX)."""
    try:
        if _POSIX:
            os.killpg(proc.pid, signal.SIGKILL if hard else signal.SIGTERM)
        elif proc.poll() is None:
            proc.kill() if hard else proc.terminate()
    except (ProcessLookupError, PermissionError):
        pass                                         # already gone


# macOS Chrome ignores TMPDIR and leaves these in the per-user temp folder after https pages and headed windows.
_SCRATCH = re.compile(r"^\.com\.google\.Chrome\.[A-Za-z0-9]{6}$")


def _darwin_temp_dir() -> Path | None:
    if sys.platform != "darwin":
        return None
    try:
        out = subprocess.run(["getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(out) if out else None


def sweep_chrome_scratch(folder: Path, since: float) -> None:
    """Delete Chrome scratch files in ``folder`` made at or after ``since`` that no process holds open, so a Chrome the
    person is running keeps everything it is using."""
    try:
        folder = folder.resolve()                    # lsof prints real paths (/private/var/... on macOS)
        found = [p for p in folder.iterdir() if _SCRATCH.match(p.name) and p.stat().st_mtime >= since]
    except OSError:
        return
    if not found:
        return
    try:
        out = subprocess.run(["lsof", "-Fn", "--", *map(str, found)], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return                                       # cannot tell what is in use: leave everything
    held = {line[1:] for line in out.splitlines() if line.startswith("n")}
    for path in found:
        if str(path) not in held:
            path.unlink(missing_ok=True)


_LIVE: set[Launched] = set()


@atexit.register
def _stop_all() -> None:
    """A browser this process started never outlives it, even when nobody called close()."""
    for launched in list(_LIVE):
        stop(launched, graceful=False)


def _tail(path: Path, limit: int = 300) -> str:
    try:
        return " ".join(path.read_text(errors="replace").split())[-limit:]
    except OSError:
        return ""
