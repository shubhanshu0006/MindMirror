from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from codexrec.sessions import (
    SessionError,
    SessionMeta,
    SessionRecord,
    build_session_dirname,
    create_session_record,
    derived_status,
    pid_exists,
    resolve_session,
    sanitize_session_name,
    update_meta,
)
from codexrec.storage import META_FILENAME, read_json, sessions_root, xdg_state_home


def test_sanitize_session_name() -> None:
    assert sanitize_session_name(" checkout refactor ") == "checkout-refactor"
    assert sanitize_session_name("codex.session_01") == "codex.session_01"


def test_sanitize_session_name_rejects_empty() -> None:
    with pytest.raises(SessionError):
        sanitize_session_name("   ")


def test_xdg_storage_paths_with_env() -> None:
    env = {"XDG_STATE_HOME": "/tmp/custom-state"}
    assert xdg_state_home(env) == Path("/tmp/custom-state")
    assert sessions_root(env) == Path("/tmp/custom-state/codexrec/sessions")


def test_xdg_storage_paths_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert xdg_state_home({}) == tmp_path / ".local" / "state"


def test_meta_creation_and_atomic_update(tmp_path: Path) -> None:
    record = create_session_record(
        name="demo",
        command=["/bin/bash"],
        cwd=tmp_path,
        recorder_pid=os.getpid(),
        rows=24,
        cols=80,
        root=tmp_path / "sessions",
    )
    payload = read_json(record.meta_path)
    assert payload["status"] == "starting"
    updated = update_meta(record, status="active", child_pid=999)
    assert read_json(updated.meta_path)["child_pid"] == 999


def _create_named_record(root: Path, name: str, session_id: str, started_at: str) -> SessionRecord:
    path = root / build_session_dirname(started_at, name, session_id)
    path.mkdir(parents=True, mode=0o700)
    meta = SessionMeta(
        id=session_id,
        name=name,
        status="finished",
        cwd=str(root),
        command=["cmd"],
        recorder_pid=os.getpid(),
        child_pid=None,
        started_at=started_at,
        ended_at=started_at,
        last_activity_at=started_at,
        exit_code=0,
        rows=24,
        cols=80,
    )
    with (path / META_FILENAME).open("w", encoding="utf-8") as handle:
        json.dump(meta.to_dict(), handle)
    return SessionRecord(meta=meta, path=path)


def test_lookup_by_full_id_prefix_and_name(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    first = _create_named_record(root, "demo", "11111111-1111-1111-1111-111111111111", "2026-01-01T00:00:00+00:00")
    second = _create_named_record(root, "demo", "22222222-2222-2222-2222-222222222222", "2026-01-02T00:00:00+00:00")

    assert resolve_session(first.meta.id, root).record.meta.id == first.meta.id
    assert resolve_session("22222222", root).record.meta.id == second.meta.id
    resolved = resolve_session("demo", root)
    assert resolved.record.meta.id == second.meta.id
    assert resolved.note is not None


def test_ambiguous_prefix_handling(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    _create_named_record(root, "demo1", "abc12345-1111-1111-1111-111111111111", "2026-01-01T00:00:00+00:00")
    _create_named_record(root, "demo2", "abc67890-2222-2222-2222-222222222222", "2026-01-02T00:00:00+00:00")
    with pytest.raises(SessionError):
        resolve_session("abc", root)


def test_stale_pid_detection(tmp_path: Path) -> None:
    record = create_session_record(
        name="live",
        command=["cmd"],
        cwd=tmp_path,
        recorder_pid=999999,
        rows=24,
        cols=80,
        root=tmp_path / "sessions",
    )
    updated = update_meta(record, status="active")
    assert derived_status(updated.meta) == "stale"


def test_pid_exists_current_process() -> None:
    assert pid_exists(os.getpid()) is True
