"""PTY recording implementation."""

from __future__ import annotations

import errno
import fcntl
import os
import pty
import selectors
import signal
import struct
import subprocess
import sys
import termios
import time
import tty
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .sessions import SessionError, SessionRecord, create_session_record, iso_now, update_meta
from .storage import EventRecord, EventWriter

TIOCSWINSZ = termios.TIOCSWINSZ
TIOCGWINSZ = termios.TIOCGWINSZ


class RecorderError(RuntimeError):
    """Raised for recorder failures."""


def get_terminal_size(fd: int) -> tuple[int, int]:
    """Return terminal rows and columns for a file descriptor."""

    packed = fcntl.ioctl(fd, TIOCGWINSZ, struct.pack("HHHH", 0, 0, 0, 0))
    rows, cols, _, _ = struct.unpack("HHHH", packed)
    return max(rows, 1), max(cols, 1)


def set_pty_size(fd: int, rows: int, cols: int) -> None:
    """Apply terminal dimensions to a PTY."""

    fcntl.ioctl(fd, TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def _drain_write(fd: int, data: bytes) -> None:
    """Write all bytes to a file descriptor."""

    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


@dataclass(slots=True)
class RecorderSignalState:
    """Mutable signal state shared by handlers and the main loop."""

    stop_requested: bool = False


class PtyRecorder:
    """Run and record an interactive PTY session."""

    def __init__(
        self,
        *,
        name: str,
        command: list[str] | None,
        cwd: Path,
        stdin_fd: int | None = None,
        stdout_fd: int | None = None,
        root: Path | None = None,
        install_signal_handlers: bool = True,
    ) -> None:
        self.name = name
        self.command = command or [os.environ.get("SHELL") or "/bin/bash"]
        self.cwd = cwd
        self.stdin_fd = stdin_fd if stdin_fd is not None else sys.stdin.fileno()
        self.stdout_fd = stdout_fd if stdout_fd is not None else sys.stdout.fileno()
        self.root = root
        self.install_signal_handlers = install_signal_handlers
        self._sequence = 0
        self._start_ns = 0
        self._signal_state = RecorderSignalState()
        self._record: SessionRecord | None = None
        self._writer: EventWriter | None = None
        self._child: subprocess.Popen[bytes] | None = None
        self._orig_termios: list[int] | None = None
        self._master_fd: int | None = None
        self._previous_handlers: dict[int, signal.Handlers] = {}

    def run(self) -> int:
        """Execute the recording session and return the child exit code."""

        if not os.isatty(self.stdin_fd):
            raise RecorderError("codexrec start requires an interactive terminal on stdin")
        if not os.isatty(self.stdout_fd):
            raise RecorderError("codexrec start requires an interactive terminal on stdout")

        rows, cols = get_terminal_size(self.stdin_fd)
        self._record = create_session_record(
            name=self.name,
            command=self.command,
            cwd=self.cwd,
            recorder_pid=os.getpid(),
            rows=rows,
            cols=cols,
            root=self.root,
        )
        self._start_ns = time.monotonic_ns()

        try:
            with EventWriter(self._record.events_path) as writer:
                self._writer = writer
                try:
                    self._emit_event("session_start", detail={"name": self._record.meta.name})
                    exit_code = self._run_child_io(rows, cols)
                    return exit_code
                except Exception as exc:
                    self._record_error(str(exc))
                    raise
                finally:
                    self._writer = None
        except Exception as exc:
            if self._record is not None:
                ended_at = iso_now()
                self._record = update_meta(
                    self._record,
                    status="failed",
                    ended_at=ended_at,
                    last_activity_at=ended_at,
                    exit_code=1,
                )
            raise
        finally:
            self._restore_terminal()
            self._restore_handlers()
            if self._master_fd is not None:
                try:
                    os.close(self._master_fd)
                except OSError:
                    pass

    def _run_child_io(self, rows: int, cols: int) -> int:
        assert self._record is not None
        master_fd, slave_fd = pty.openpty()
        self._master_fd = master_fd
        set_pty_size(slave_fd, rows, cols)

        try:
            child = subprocess.Popen(
                self.command,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                cwd=self.cwd,
                preexec_fn=os.setsid,
                close_fds=True,
            )
        except FileNotFoundError as exc:
            os.close(slave_fd)
            raise RecorderError(f"Failed to execute child process: {self.command[0]}") from exc
        except Exception:
            os.close(slave_fd)
            raise
        finally:
            try:
                os.close(slave_fd)
            except OSError:
                pass

        self._child = child
        self._record = update_meta(
            self._record,
            status="active",
            child_pid=child.pid,
            last_activity_at=iso_now(),
        )
        self._emit_event("process_start", detail={"child_pid": child.pid, "command": self.command})
        self._install_handlers()
        self._set_raw_terminal()

        selector = selectors.DefaultSelector()
        selector.register(self.stdin_fd, selectors.EVENT_READ)
        selector.register(master_fd, selectors.EVENT_READ)
        exit_code: int | None = None
        try:
            while True:
                wait_result = child.poll()
                if wait_result is not None and exit_code is None:
                    exit_code = wait_result
                for key, _ in selector.select(timeout=0.1):
                    if key.fd == self.stdin_fd:
                        data = os.read(self.stdin_fd, 4096)
                        if data:
                            _drain_write(master_fd, data)
                            self._emit_bytes("input", data)
                    elif key.fd == master_fd:
                        try:
                            data = os.read(master_fd, 4096)
                        except OSError as exc:
                            if exc.errno == errno.EIO:
                                data = b""
                            else:
                                raise
                        if data:
                            _drain_write(self.stdout_fd, data)
                            self._emit_bytes("output", data)
                if exit_code is not None:
                    try:
                        trailing = os.read(master_fd, 4096)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            trailing = b""
                        else:
                            raise
                    if trailing:
                        _drain_write(self.stdout_fd, trailing)
                        self._emit_bytes("output", trailing)
                    else:
                        break
        finally:
            selector.close()

        if exit_code is None:
            exit_code = child.wait()
        ended_at = iso_now()
        self._emit_event("process_exit", detail={"child_pid": child.pid, "exit_code": exit_code})
        final_status = "stopped" if self._signal_state.stop_requested else "finished"
        self._emit_event("session_end", detail={"status": final_status, "exit_code": exit_code})
        self._record = update_meta(
            self._record,
            status=final_status,
            ended_at=ended_at,
            last_activity_at=ended_at,
            exit_code=exit_code,
        )
        return exit_code

    def _set_raw_terminal(self) -> None:
        self._orig_termios = termios.tcgetattr(self.stdin_fd)
        tty.setraw(self.stdin_fd, when=termios.TCSANOW)

    def _restore_terminal(self) -> None:
        if self._orig_termios is not None:
            try:
                termios.tcsetattr(self.stdin_fd, termios.TCSANOW, self._orig_termios)
            except termios.error:
                pass
            self._orig_termios = None

    def _install_handlers(self) -> None:
        if not self.install_signal_handlers:
            return
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGWINCH, signal.SIGINT):
            self._previous_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, self._make_signal_handler(sig))

    def _restore_handlers(self) -> None:
        for sig, handler in self._previous_handlers.items():
            signal.signal(sig, handler)
        self._previous_handlers.clear()

    def _make_signal_handler(self, sig: int) -> Callable[[int, object], None]:
        def handler(signum: int, _frame: object) -> None:
            if signum == signal.SIGWINCH:
                self._handle_resize()
                return
            if signum in {signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT}:
                self._signal_state.stop_requested = True
            self._emit_event("signal", detail={"signal": signal.Signals(signum).name})
            self._forward_signal(signum)

        return handler

    def _handle_resize(self) -> None:
        if self._master_fd is None or self._record is None:
            return
        rows, cols = get_terminal_size(self.stdin_fd)
        set_pty_size(self._master_fd, rows, cols)
        self._record = update_meta(
            self._record,
            rows=rows,
            cols=cols,
            last_activity_at=iso_now(),
        )
        self._emit_event("resize", detail={"rows": rows, "cols": cols})

    def _forward_signal(self, signum: int) -> None:
        if self._child is None:
            return
        try:
            os.killpg(self._child.pid, signum)
        except ProcessLookupError:
            pass

    def _emit_event(self, event_type: str, *, detail: dict[str, object] | None = None) -> None:
        if self._writer is None or self._record is None:
            return
        self._sequence += 1
        now = iso_now()
        self._writer.write(
            EventRecord(
                sequence=self._sequence,
                t_ns=time.monotonic_ns() - self._start_ns,
                wall_time=now,
                type=event_type,
                detail=detail,
            )
        )
        self._record = update_meta(self._record, last_activity_at=now)

    def _emit_bytes(self, event_type: str, data: bytes) -> None:
        if self._writer is None or self._record is None:
            return
        self._sequence += 1
        now = iso_now()
        self._writer.write(
            EventRecord.from_bytes(
                sequence=self._sequence,
                t_ns=time.monotonic_ns() - self._start_ns,
                wall_time=now,
                event_type=event_type,
                data=data,
            )
        )
        self._record = update_meta(self._record, last_activity_at=now)

    def _record_error(self, message: str) -> None:
        if self._writer is None or self._writer.closed:
            return
        self._emit_event("error", detail={"message": message})
