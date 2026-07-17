from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from codexrec.analysis import (
    AnalysisError,
    analyze_session_record,
    build_analysis_context,
    call_openai_analysis,
    format_analysis_report,
    redact_text,
)
from codexrec.sessions import SessionMeta, SessionRecord, build_session_dirname
from codexrec.storage import EventRecord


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
        EventRecord.from_bytes(
            sequence=1,
            t_ns=1_000,
            wall_time=started_at,
            event_type="input",
            data=b"fix this with sk-demo-secret-token\n",
        ),
        EventRecord.from_bytes(
            sequence=2,
            t_ns=2_000,
            wall_time=started_at,
            event_type="output",
            data=b"Use a smaller prompt and include constraints.\n",
        ),
    ]
    (path / "events.jsonl").write_text(
        "".join(json.dumps(event.to_dict(), separators=(",", ":")) + "\n" for event in events),
        encoding="utf-8",
    )
    return SessionRecord(meta=meta, path=path)


class _FakeResponse:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None


def test_redact_text_masks_likely_secrets() -> None:
    assert "[REDACTED_SECRET]" in redact_text("Bearer abcdefghijklmnopqrstuvwxyz012345")
    assert "[REDACTED_SECRET]" in redact_text("sk-demo-secret-token")


def test_build_analysis_context_redacts_and_filters(tmp_path: Path) -> None:
    record = _write_session(
        tmp_path / "sessions",
        name="demo",
        session_id="11111111-1111-1111-1111-111111111111",
        started_at="2026-01-01T00:00:00+00:00",
    )

    context = build_analysis_context(record, max_transcript_chars=5000, min_confidence=0.6)

    assert context["session"]["id"] == record.meta.id
    assert context["transcript_filters"]["kept_turns"] == 2
    serialized = json.dumps(context)
    assert "sk-demo-secret-token" not in serialized
    assert "[REDACTED_SECRET]" in serialized


def test_call_openai_analysis_parses_structured_output(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "output": [
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": json.dumps(
                            {
                                "overall_summary": "The user is iterative but underspecified.",
                                "intended_outcome": "Get a fix and understand the desired output shape.",
                                "how_user_asked": "The user asked briefly and left constraints implicit.",
                                "ai_interpretation": "The AI interpreted the request as a generic fix request.",
                                "interaction_patterns": ["Short prompts", "Frequent course correction"],
                                "prompt_improvements": [
                                    {
                                        "issue": "Prompt lacks constraints",
                                        "evidence": "The user asked for a fix without desired output shape.",
                                        "better_prompt": "Fix this and return a patch plus a short explanation.",
                                    }
                                ],
                                "conversation_repair_points": [
                                    {
                                        "issue": "Constraints were not clarified early.",
                                        "evidence": "Neither side established the expected output format.",
                                        "suggested_repair": "The user or AI should have clarified the desired deliverable before continuing.",
                                    }
                                ],
                                "apparent_resolution": {
                                    "status": "partially_resolved",
                                    "evidence": "A path forward was suggested but the final desired output was not confirmed.",
                                    "next_step": "Confirm the required output format and rerun the request with explicit constraints.",
                                },
                                "suspicious_activity": [],
                            }
                        ),
                    }
                ],
            }
        ]
    }

    monkeypatch.setattr("codexrec.analysis.request.urlopen", lambda req, timeout=60.0: _FakeResponse(payload))

    parsed, raw = call_openai_analysis({"demo": True}, model="gpt-5.6", api_key="test-key")

    assert parsed["overall_summary"].startswith("The user is iterative")
    assert parsed["intended_outcome"].startswith("Get a fix")
    assert raw["output"][0]["type"] == "message"


def test_analyze_session_record_and_report(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    record = _write_session(
        tmp_path / "sessions",
        name="demo",
        session_id="11111111-1111-1111-1111-111111111111",
        started_at="2026-01-01T00:00:00+00:00",
    )

    payload = {
        "output_text": json.dumps(
            {
                "overall_summary": "The user moves fast but often omits constraints.",
                "intended_outcome": "Understand how to fix the issue and what the correct result should be.",
                "how_user_asked": "The request was understandable but underspecified.",
                "ai_interpretation": "The AI treated the request as a generic debugging task.",
                "interaction_patterns": ["Brief asks", "Needs clearer acceptance criteria"],
                "prompt_improvements": [
                    {
                        "issue": "Missing success criteria",
                        "evidence": "The input only says 'fix this'.",
                        "better_prompt": "Fix this issue and explain the root cause, patch, and validation steps.",
                    }
                ],
                "conversation_repair_points": [
                    {
                        "issue": "The AI should have clarified the expected outcome sooner.",
                        "evidence": "The user's request did not specify validation criteria.",
                        "suggested_repair": "Ask one clarifying question or state an explicit assumption before proposing a fix.",
                    }
                ],
                "apparent_resolution": {
                    "status": "unresolved",
                    "evidence": "The interaction lacks confirmation that the fix solved the problem.",
                    "next_step": "Run validation or ask the user to confirm the expected result.",
                },
                "suspicious_activity": [
                    {
                        "label": "Possible secret exposure",
                        "severity": "medium",
                        "evidence": "A token-like string appeared in the prompt.",
                        "explanation": "Secrets should be redacted before sharing transcripts with external systems.",
                    }
                ],
            }
        )
    }

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr("codexrec.analysis.request.urlopen", lambda req, timeout=60.0: _FakeResponse(payload))

    result = analyze_session_record(record, model="gpt-5.6", api_key="test-key")
    report = format_analysis_report(result)

    assert result.model == "gpt-5.6"
    assert result.intended_outcome.startswith("Understand how to fix")
    assert result.apparent_resolution.status == "unresolved"
    assert result.prompt_improvements[0].issue == "Missing success criteria"
    assert "Possible secret exposure" in report
    assert "How the AI interpreted it" in report


def test_call_openai_analysis_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(AnalysisError):
        call_openai_analysis({"demo": True}, model="gpt-5.6")
