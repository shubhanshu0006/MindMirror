"""Storage and serialization primitives for codexrec."""

from __future__ import annotations

import base64
import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 1
META_FILENAME = "meta.json"
EVENTS_FILENAME = "events.jsonl"


class StorageError(RuntimeError):
    """Raised for storage-related failures."""


@dataclass(slots=True)
class EventRecord:
    """A single persisted session event."""

    sequence: int
    t_ns: int
    wall_time: str
    type: str
    data_b64: str | None = None
    size: int | None = None
    detail: dict[str, Any] | None = None
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": self.schema_version,
            "sequence": self.sequence,
            "t_ns": self.t_ns,
            "wall_time": self.wall_time,
            "type": self.type,
        }
        if self.data_b64 is not None:
            payload["data_b64"] = self.data_b64
        if self.size is not None:
            payload["size"] = self.size
        if self.detail:
            payload.update(self.detail)
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "EventRecord":
        known_keys = {
            "schema_version",
            "sequence",
            "t_ns",
            "wall_time",
            "type",
            "data_b64",
            "size",
        }
        detail = {key: value for key, value in payload.items() if key not in known_keys}
        return cls(
            schema_version=int(payload["schema_version"]),
            sequence=int(payload["sequence"]),
            t_ns=int(payload["t_ns"]),
            wall_time=str(payload["wall_time"]),
            type=str(payload["type"]),
            data_b64=payload.get("data_b64"),
            size=payload.get("size"),
            detail=detail or None,
        )

    @classmethod
    def from_bytes(
        cls,
        *,
        sequence: int,
        t_ns: int,
        wall_time: str,
        event_type: str,
        data: bytes,
        detail: dict[str, Any] | None = None,
    ) -> "EventRecord":
        return cls(
            sequence=sequence,
            t_ns=t_ns,
            wall_time=wall_time,
            type=event_type,
            data_b64=encode_bytes(data),
            size=len(data),
            detail=detail,
        )

    def decode_bytes(self) -> bytes:
        if self.data_b64 is None:
            raise ValueError(f"Event {self.sequence} does not contain byte payloads")
        return decode_bytes(self.data_b64)


def encode_bytes(data: bytes) -> str:
    """Encode raw bytes for JSON storage."""

    return base64.b64encode(data).decode("ascii")


def decode_bytes(data_b64: str) -> bytes:
    """Decode a base64-encoded event payload."""

    return base64.b64decode(data_b64.encode("ascii"), validate=True)


def xdg_state_home(env: dict[str, str] | None = None) -> Path:
    """Return the XDG state home directory."""

    values = env or os.environ
    raw = values.get("XDG_STATE_HOME")
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".local" / "state"


def sessions_root(env: dict[str, str] | None = None) -> Path:
    """Return the root directory that stores all sessions."""

    return xdg_state_home(env) / "codexrec" / "sessions"


def ensure_private_dir(path: Path) -> None:
    """Create a private directory if needed and enforce user-only permissions."""

    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write JSON with restrictive permissions."""

    ensure_private_dir(path.parent)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        os.chmod(temp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=False)
            handle.write("\n")
            handle.flush()
        os.replace(temp_path, path)
        os.chmod(path, 0o600)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def append_jsonl(path: Path, payloads: Iterable[dict[str, Any]]) -> None:
    """Append newline-delimited JSON payloads to a file."""

    ensure_private_dir(path.parent)
    fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "a", encoding="utf-8", buffering=1) as handle:
            for payload in payloads:
                handle.write(json.dumps(payload, separators=(",", ":")))
                handle.write("\n")
            handle.flush()
    finally:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def read_json(path: Path) -> dict[str, Any]:
    """Read a JSON object from disk."""

    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except FileNotFoundError as exc:
        raise StorageError(f"Missing file: {path}") from exc
    except json.JSONDecodeError as exc:
        raise StorageError(f"Corrupt JSON in {path}: {exc}") from exc

    if not isinstance(payload, dict):
        raise StorageError(f"Expected JSON object in {path}")
    return payload


class EventWriter:
    """Buffered JSONL event writer with explicit flush semantics."""

    def __init__(self, path: Path) -> None:
        ensure_private_dir(path.parent)
        fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        self._path = path
        self._handle = os.fdopen(fd, "a", encoding="utf-8", buffering=1)

    def write(self, event: EventRecord) -> None:
        self._handle.write(json.dumps(event.to_dict(), separators=(",", ":")))
        self._handle.write("\n")
        self._handle.flush()

    def close(self) -> None:
        if not self._handle.closed:
            self._handle.flush()
            self._handle.close()
            try:
                os.chmod(self._path, 0o600)
            except OSError:
                pass

    @property
    def closed(self) -> bool:
        """Return whether the underlying file handle has been closed."""

        return self._handle.closed

    def __enter__(self) -> "EventWriter":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()
