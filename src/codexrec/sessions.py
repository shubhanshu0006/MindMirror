"""Session metadata helpers and lookup logic."""

from __future__ import annotations

import json
import os
import re
import signal
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .storage import EVENTS_FILENAME, META_FILENAME, SCHEMA_VERSION, StorageError, atomic_write_json, read_json, sessions_root

ACTIVE_STATUSES = {"starting", "active"}
FINAL_STATUSES = {"finished", "failed", "stopped", "stale"}
VALID_STATUSES = ACTIVE_STATUSES | FINAL_STATUSES
SESSION_NAME_PATTERN = re.compile(r"[^a-zA-Z0-9._-]+")


class SessionError(RuntimeError):
    """Raised for session validation and lookup failures."""


@dataclass(slots=True)
class SessionMeta:
    """In-memory representation of session metadata."""

    id: str
    name: str
    status: str
    cwd: str
    command: list[str]
    recorder_pid: int
    child_pid: int | None
    started_at: str
    ended_at: str | None
    last_activity_at: str
    exit_code: int | None
    rows: int
    cols: int
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "SessionMeta":
        try:
            meta = cls(
                schema_version=int(payload["schema_version"]),
                id=str(payload["id"]),
                name=str(payload["name"]),
                status=str(payload["status"]),
                cwd=str(payload["cwd"]),
                command=[str(item) for item in payload["command"]],
                recorder_pid=int(payload["recorder_pid"]),
                child_pid=None if payload.get("child_pid") is None else int(payload["child_pid"]),
                started_at=str(payload["started_at"]),
                ended_at=payload.get("ended_at"),
                last_activity_at=str(payload["last_activity_at"]),
                exit_code=None if payload.get("exit_code") is None else int(payload["exit_code"]),
                rows=int(payload["rows"]),
                cols=int(payload["cols"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise StorageError(f"Corrupt metadata payload: {exc}") from exc
        if meta.status not in VALID_STATUSES:
            raise StorageError(f"Unsupported session status: {meta.status}")
        return meta


@dataclass(slots=True)
class SessionRecord:
    """Resolved session metadata alongside its directory."""

    meta: SessionMeta
    path: Path

    @property
    def meta_path(self) -> Path:
        return self.path / META_FILENAME

    @property
    def events_path(self) -> Path:
        return self.path / EVENTS_FILENAME


@dataclass(slots=True)
class ResolvedSession:
    """Lookup result with an optional selection note."""

    record: SessionRecord
    note: str | None = None


def iso_now() -> str:
    """Return an ISO-8601 timestamp in UTC."""

    return datetime.now(timezone.utc).isoformat()


def sanitize_session_name(name: str) -> str:
    """Validate and sanitize a human-provided session name."""

    cleaned = name.strip()
    if not cleaned:
        raise SessionError("Session name cannot be empty")
    sanitized = SESSION_NAME_PATTERN.sub("-", cleaned).strip("._-")
    sanitized = re.sub(r"-{2,}", "-", sanitized)
    if not sanitized:
        raise SessionError("Session name is invalid after sanitization")
    if len(sanitized) > 64:
        sanitized = sanitized[:64].rstrip("._-")
    if not sanitized:
        raise SessionError("Session name is invalid after sanitization")
    return sanitized


def build_session_dirname(started_at: str, name: str, session_id: str) -> str:
    """Create the session directory name."""

    stamp = datetime.fromisoformat(started_at).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{name}-{session_id[:8]}"


def create_session_record(
    *,
    name: str,
    command: list[str],
    cwd: Path,
    recorder_pid: int,
    rows: int,
    cols: int,
    root: Path | None = None,
) -> SessionRecord:
    """Create a new session directory and initial metadata."""

    session_id = str(uuid.uuid4())
    started_at = iso_now()
    sanitized_name = sanitize_session_name(name)
    base_root = root or sessions_root()
    base_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(base_root, 0o700)
    session_path = base_root / build_session_dirname(started_at, sanitized_name, session_id)
    session_path.mkdir(mode=0o700)
    meta = SessionMeta(
        id=session_id,
        name=sanitized_name,
        status="starting",
        cwd=str(cwd.resolve()),
        command=command,
        recorder_pid=recorder_pid,
        child_pid=None,
        started_at=started_at,
        ended_at=None,
        last_activity_at=started_at,
        exit_code=None,
        rows=rows,
        cols=cols,
    )
    write_meta(SessionRecord(meta=meta, path=session_path))
    return SessionRecord(meta=meta, path=session_path)


def write_meta(record: SessionRecord) -> None:
    """Persist metadata atomically."""

    atomic_write_json(record.meta_path, record.meta.to_dict())


def update_meta(record: SessionRecord, **changes: Any) -> SessionRecord:
    """Update and persist session metadata."""

    payload = record.meta.to_dict()
    payload.update(changes)
    updated = SessionMeta.from_dict(payload)
    next_record = SessionRecord(meta=updated, path=record.path)
    write_meta(next_record)
    return next_record


def load_session(path: Path) -> SessionRecord:
    """Load a session from disk."""

    meta_payload = read_json(path / META_FILENAME)
    meta = SessionMeta.from_dict(meta_payload)
    return SessionRecord(meta=meta, path=path)


def iter_sessions(root: Path | None = None) -> list[SessionRecord]:
    """Load all session directories, newest first."""

    base = root or sessions_root()
    if not base.exists():
        return []
    records: list[SessionRecord] = []
    for path in sorted((item for item in base.iterdir() if item.is_dir()), reverse=True):
        try:
            records.append(load_session(path))
        except StorageError as exc:
            raise SessionError(str(exc)) from exc
    return records


def pid_exists(pid: int | None) -> bool:
    """Check whether a PID appears to still exist."""

    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def derived_status(meta: SessionMeta) -> str:
    """Return the effective status without mutating stored metadata."""

    if meta.status in ACTIVE_STATUSES and not pid_exists(meta.recorder_pid):
        return "stale"
    return meta.status


def sort_key(record: SessionRecord) -> tuple[int, str]:
    """Sort active sessions first, then by newest start time."""

    status = derived_status(record.meta)
    active_rank = 0 if status in ACTIVE_STATUSES else 1
    return (active_rank, record.meta.started_at)


def resolve_session(identifier: str, root: Path | None = None) -> ResolvedSession:
    """Resolve a session by full ID, unique prefix, or name."""

    records = iter_sessions(root)
    if not records:
        raise SessionError("No recorded sessions found")

    by_full = [record for record in records if record.meta.id == identifier]
    if by_full:
        return ResolvedSession(record=by_full[0])

    prefix_matches = [record for record in records if record.meta.id.startswith(identifier)]
    if prefix_matches:
        if len(prefix_matches) > 1:
            raise SessionError(
                f"Ambiguous session ID prefix '{identifier}' matches "
                + ", ".join(record.meta.id[:8] for record in prefix_matches)
            )
        return ResolvedSession(record=prefix_matches[0])

    name_matches = [record for record in records if record.meta.name == identifier]
    if name_matches:
        name_matches.sort(key=lambda record: record.meta.started_at, reverse=True)
        note = None
        if len(name_matches) > 1:
            selected = name_matches[0].meta.id[:8]
            note = f"Selected most recent session named '{identifier}' ({selected})"
        return ResolvedSession(record=name_matches[0], note=note)

    raise SessionError(f"Session not found: {identifier}")


def format_duration(started_at: str, ended_at: str | None) -> str:
    """Render a human-readable duration."""

    start = datetime.fromisoformat(started_at)
    end = datetime.fromisoformat(ended_at) if ended_at else datetime.now(timezone.utc)
    delta = max(0, int((end - start).total_seconds()))
    hours, rem = divmod(delta, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours:d}h{minutes:02d}m{seconds:02d}s"
    if minutes:
        return f"{minutes:d}m{seconds:02d}s"
    return f"{seconds:d}s"


def format_command(command: list[str]) -> str:
    """Render the command for list output."""

    return " ".join(command)


def safe_read_proc_cmdline(pid: int) -> str | None:
    """Read a process cmdline from /proc when available."""

    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    parts = [part.decode("utf-8", errors="replace") for part in raw.split(b"\0") if part]
    return " ".join(parts) if parts else None
