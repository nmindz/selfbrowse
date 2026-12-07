"""A browser Selfbrowse starts leaves nothing behind once it is closed, and never touches files another Chrome is using."""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from selfbrowse import Browser
from selfbrowse.cdp.launch import sweep_chrome_scratch

_OWNER = """
import sys, time
sys.path.insert(0, sys.argv[1])
from selfbrowse import Browser
b = Browser().start()
print(b._launched.process.pid, flush=True)
time.sleep(120)
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.browser
@pytest.mark.skipif(os.name != "posix", reason="process groups")
def test_chrome_dies_with_the_process_that_started_it():
    """Even a SIGKILL, which skips every cleanup hook, must not leave a Chrome running on its own, or its files."""
    src = str(Path(__file__).resolve().parents[1] / "src")
    tmp = Path(tempfile.mkdtemp(prefix="sbt-", dir="/tmp"))     # short, like a real TMPDIR (pytest's would be too deep)
    try:
        owner = subprocess.Popen([sys.executable, "-c", _OWNER, src], stdout=subprocess.PIPE, text=True,
                                 env={**os.environ, "TMPDIR": str(tmp)})
        chrome = int(owner.stdout.readline())
        assert _alive(chrome)
        owner.send_signal(signal.SIGKILL)
        owner.wait()
        deadline = time.monotonic() + 10
        while (_alive(chrome) or any(tmp.iterdir())) and time.monotonic() < deadline:
            time.sleep(0.1)
        alive = _alive(chrome)
        if alive:                                                # do not leave it running if the test fails
            try:
                os.killpg(chrome, signal.SIGKILL)
            except ProcessLookupError:
                os.kill(chrome, signal.SIGKILL)
        assert not alive
        assert sorted(p.name for p in tmp.iterdir()) == []       # the run's temp folder went with it
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@pytest.mark.browser
def test_closing_the_browser_leaves_the_temp_folder_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with Browser() as b:
        b.page.goto("about:blank")
    assert sorted(p.name for p in tmp_path.iterdir()) == []


@pytest.mark.skipif(shutil.which("lsof") is None, reason="needs lsof")
def test_sweep_removes_only_new_scratch_files_nobody_holds_open(tmp_path):
    session_start = time.time()
    old = tmp_path / ".com.google.Chrome.OldOne"           # from before the session: not ours
    old.write_bytes(b"x")
    os.utime(old, (session_start - 60, session_start - 60))
    ours = tmp_path / ".com.google.Chrome.Ours01"
    ours.write_bytes(b"x")
    in_use = tmp_path / ".com.google.Chrome.InUse1"          # still open, as a running Chrome's file would be
    in_use.write_bytes(b"x")
    other = tmp_path / "unrelated.txt"
    other.write_bytes(b"x")
    with open(in_use, "rb"):
        sweep_chrome_scratch(tmp_path, since=session_start - 1)
    assert sorted(p.name for p in tmp_path.iterdir()) == [".com.google.Chrome.InUse1", ".com.google.Chrome.OldOne",
                                                           "unrelated.txt"]
