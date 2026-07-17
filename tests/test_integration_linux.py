from __future__ import annotations

import json
import os
import pty
import subprocess
import sys
import time
from pathlib import Path

import pytest


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only integration test")


def test_recorded_interactive_session_round_trip(tmp_path: Path) -> None:
    user_master, user_slave = pty.openpty()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path.cwd() / "src")
    env["XDG_STATE_HOME"] = str(tmp_path / "state")

    child_code = (
        "import sys; "
        "sys.stdout.write('READY\\n'); sys.stdout.flush(); "
        "line = sys.stdin.readline(); "
        "sys.stdout.write('ECHO:' + line); sys.stdout.flush()"
    )
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "codexrec",
            "start",
            "demo",
            "--",
            sys.executable,
            "-c",
            child_code,
        ],
        stdin=user_slave,
        stdout=user_slave,
        stderr=user_slave,
        env=env,
        cwd=Path.cwd(),
        close_fds=True,
    )

    os.close(user_slave)
    time.sleep(0.4)
    initial = os.read(user_master, 4096)
    assert b"READY" in initial
    os.write(user_master, b"hello from test\n")

    output = b""
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            chunk = os.read(user_master, 4096)
        except OSError:
            break
        output += chunk
        if b"ECHO:hello from test" in output:
            break

    assert b"ECHO:hello from test" in output
    assert proc.wait(timeout=5) == 0

    sessions_root = tmp_path / "state" / "codexrec" / "sessions"
    session_dirs = [path for path in sessions_root.iterdir() if path.is_dir()]
    assert len(session_dirs) == 1
    session_dir = session_dirs[0]
    meta = json.loads((session_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["exit_code"] == 0

    events = [json.loads(line) for line in (session_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    event_types = [event["type"] for event in events]
    assert "input" in event_types
    assert "output" in event_types


def test_start_with_missing_child_reports_clean_error(tmp_path: Path) -> None:
    user_master, user_slave = pty.openpty()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path.cwd() / "src")
    env["XDG_STATE_HOME"] = str(tmp_path / "state")

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "codexrec",
            "start",
            "missing-child",
            "--",
            "definitely-not-a-real-command-for-codexrec",
        ],
        stdin=user_slave,
        stdout=user_slave,
        stderr=user_slave,
        env=env,
        cwd=Path.cwd(),
        close_fds=True,
    )

    os.close(user_slave)
    output = b""
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            chunk = os.read(user_master, 4096)
        except OSError:
            break
        if not chunk:
            break
        output += chunk

    assert proc.wait(timeout=5) == 1
    assert b"Error: Failed to execute child process: definitely-not-a-real-command-for-codexrec" in output
    assert b"Traceback" not in output

    sessions_root = tmp_path / "state" / "codexrec" / "sessions"
    session_dirs = [path for path in sessions_root.iterdir() if path.is_dir()]
    assert len(session_dirs) == 1
    session_dir = session_dirs[0]
    meta = json.loads((session_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "failed"
    assert meta["exit_code"] == 1

    events = [json.loads(line) for line in (session_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    event_types = [event["type"] for event in events]
    assert "error" in event_types
