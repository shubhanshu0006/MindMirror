from __future__ import annotations

import json
import os
from io import BytesIO
from pathlib import Path

import pytest

from codexrec.analysis import (
    ApparentResolution,
    ConversationRepairPoint,
    PromptImprovement,
    SessionAnalysis,
    SuspiciousActivity,
    collect_event_stats,
)
from codexrec.sessions import SessionMeta, SessionRecord, build_session_dirname
from codexrec.storage import EventRecord
from codexrec.ui import create_dashboard_handler, serialize_session_detail, serialize_session_summary


def _write_session(root: Path, *, name: str, session_id: str, started_at: str) -> SessionRecord:
    path = root / build_session_dirname(started_at, name, session_id)
    path.mkdir(parents=True, mode=0o700)
    meta = SessionMeta(
        id=session_id,
        name=name,
        status="finished",
        cwd=str(root),
        command=["codex"],
        recorder_pid=os.getpid(),
        child_pid=1234,
        started_at=started_at,
        ended_at="2026-01-01T00:03:00+00:00",
        last_activity_at="2026-01-01T00:03:00+00:00",
        exit_code=0,
        rows=24,
        cols=80,
    )
    (path / "meta.json").write_text(json.dumps(meta.to_dict()), encoding="utf-8")
    events = [
        EventRecord(sequence=1, t_ns=0, wall_time=started_at, type="session_start", detail={"name": name}),
        EventRecord.from_bytes(
            sequence=2,
            t_ns=1_000,
            wall_time=started_at,
            event_type="input",
            data=b"hello\n",
        ),
        EventRecord.from_bytes(
            sequence=3,
            t_ns=2_000,
            wall_time=started_at,
            event_type="output",
            data=b"hello\r\nHi there\n",
        ),
        EventRecord(sequence=4, t_ns=3_000, wall_time=started_at, type="session_end", detail={"status": "finished"}),
    ]
    (path / "events.jsonl").write_text(
        "".join(json.dumps(event.to_dict(), separators=(",", ":")) + "\n" for event in events),
        encoding="utf-8",
    )
    return SessionRecord(meta=meta, path=path)


def test_collect_event_stats_and_serializers(tmp_path: Path) -> None:
    record = _write_session(
        tmp_path / "sessions",
        name="demo",
        session_id="11111111-1111-1111-1111-111111111111",
        started_at="2026-01-01T00:00:00+00:00",
    )

    stats = collect_event_stats(record)
    assert stats.total_events == 4
    assert stats.input_events == 1
    assert stats.output_events == 1
    assert stats.input_bytes == 6
    assert stats.output_bytes == 16

    summary = serialize_session_summary(record)
    assert summary["name"] == "demo"
    assert summary["stats"]["output_events"] == 1

    detail = serialize_session_detail(record)
    assert detail["session"]["short_id"] == "11111111"
    assert [turn["role"] for turn in detail["transcript"]] == ["user", "assistant"]
    assert detail["transcript"][1]["content"] == "Hi there"


def _run_handler_request(
    handler_cls: type,
    method: str,
    path: str,
    *,
    body: bytes = b"",
) -> tuple[int, bytes, str]:
    handler = handler_cls.__new__(handler_cls)
    handler.path = path
    handler.command = method
    handler.headers = {"Content-Length": str(len(body))}
    handler.rfile = BytesIO(body)
    handler.wfile = BytesIO()
    handler._status_code = None
    handler._content_type = ""
    handler.send_response = lambda code: setattr(handler, "_status_code", code)
    handler.send_header = lambda key, value: setattr(handler, "_content_type", value) if key == "Content-Type" else None
    handler.end_headers = lambda: None
    getattr(handler, f"do_{method}")()
    return handler._status_code, handler.wfile.getvalue(), handler._content_type


def test_dashboard_http_endpoints(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    record = _write_session(
        root,
        name="demo",
        session_id="11111111-1111-1111-1111-111111111111",
        started_at="2026-01-01T00:00:00+00:00",
    )

    handler_cls = create_dashboard_handler(root)

    status, body, content_type = _run_handler_request(handler_cls, "GET", "/api/sessions")
    assert status == 200
    assert content_type.startswith("application/json")
    sessions = json.loads(body)
    assert len(sessions) == 1
    assert sessions[0]["id"] == record.meta.id

    status, body, _ = _run_handler_request(handler_cls, "GET", f"/api/sessions/{record.meta.id[:8]}")
    assert status == 200
    detail = json.loads(body)
    assert detail["session"]["name"] == "demo"

    status, body, content_type = _run_handler_request(handler_cls, "GET", "/")
    assert status == 200
    assert content_type.startswith("text/html")
    assert "MindMirror Dashboard" in body.decode("utf-8")


def test_dashboard_analysis_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "sessions"
    record = _write_session(
        root,
        name="demo",
        session_id="11111111-1111-1111-1111-111111111111",
        started_at="2026-01-01T00:00:00+00:00",
    )

    captured: dict[str, object] = {}

    def _fake_analyze(
        _record: SessionRecord,
        *,
        model: str | None = None,
        api_key: str | None = None,
    ) -> SessionAnalysis:
        captured["model"] = model
        captured["api_key"] = api_key
        return SessionAnalysis(
            session_id=_record.meta.id,
            model=model or "gpt-5.6",
            overall_summary="The user needs clearer prompts.",
            intended_outcome="Understand the project flow.",
            how_user_asked="The user asked directly but with limited constraints.",
            ai_interpretation="The AI interpreted the request as a repository walkthrough.",
            interaction_patterns=["Short asks"],
            prompt_improvements=[
                PromptImprovement(
                    issue="Missing constraints",
                    evidence="The prompt is too short.",
                    better_prompt="Fix this and include validation steps.",
                )
            ],
            conversation_repair_points=[
                ConversationRepairPoint(
                    issue="The expected depth was not clarified.",
                    evidence="The prompt did not specify architectural depth.",
                    suggested_repair="Ask whether the user wants a high-level or file-by-file flow.",
                )
            ],
            apparent_resolution=ApparentResolution(
                status="partially_resolved",
                evidence="The AI explained the flow but no confirmation was captured.",
                next_step="Ask whether the user wants a deeper drill-down.",
            ),
            suspicious_activity=[
                SuspiciousActivity(
                    label="Possible secret exposure",
                    severity="medium",
                    evidence="A token-like string was present.",
                    explanation="Secrets should be redacted before external analysis.",
                )
            ],
            raw_response={},
        )

    monkeypatch.setattr("codexrec.ui.analyze_session_record", _fake_analyze)
    handler_cls = create_dashboard_handler(root)

    status, body, content_type = _run_handler_request(
        handler_cls,
        "POST",
        f"/api/sessions/{record.meta.id[:8]}/analyze",
        body=json.dumps({"model": "gpt-5.4", "api_key": "sk-test"}).encode("utf-8"),
    )

    assert status == 200
    assert content_type.startswith("application/json")
    payload = json.loads(body)
    assert payload["model"] == "gpt-5.4"
    assert payload["intended_outcome"] == "Understand the project flow."
    assert payload["prompt_improvements"][0]["issue"] == "Missing constraints"
    assert captured["model"] == "gpt-5.4"
    assert captured["api_key"] == "sk-test"
