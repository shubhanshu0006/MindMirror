from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from codexrec.replay import (
    ReplayError,
    build_transcript,
    format_reconstruction,
    normalize_terminal_text,
    parse_jsonl_chunk,
)
from codexrec.sessions import SessionMeta, SessionRecord
from codexrec.storage import EventRecord, decode_bytes, encode_bytes


def test_event_serialization_and_deserialization() -> None:
    event = EventRecord.from_bytes(
        sequence=1,
        t_ns=5,
        wall_time="2026-01-01T00:00:00+00:00",
        event_type="output",
        data=b"hello\n",
    )
    restored = EventRecord.from_dict(event.to_dict())
    assert restored.decode_bytes() == b"hello\n"


def test_base64_round_trip() -> None:
    payload = b"\x00\x01\xffhello"
    assert decode_bytes(encode_bytes(payload)) == payload


def test_replay_tolerates_partial_line() -> None:
    event = EventRecord.from_bytes(
        sequence=1,
        t_ns=1,
        wall_time="2026-01-01T00:00:00+00:00",
        event_type="output",
        data=b"ok",
    )
    data = json.dumps(event.to_dict()).encode("utf-8") + b"\n" + b'{"sequence":2'
    parsed = parse_jsonl_chunk(data, tolerate_partial=True)
    assert len(parsed.events) == 1
    assert parsed.partial == b'{"sequence":2'


def test_replay_rejects_malformed_line() -> None:
    with pytest.raises(ReplayError):
        parse_jsonl_chunk(b'{"bad":\n', tolerate_partial=False)


def test_format_reconstruction_includes_input_and_output() -> None:
    record = SessionRecord(
        meta=SessionMeta(
            id="11111111-1111-1111-1111-111111111111",
            name="demo",
            status="finished",
            cwd="/tmp/demo",
            command=["/bin/bash"],
            recorder_pid=os.getpid(),
            child_pid=1234,
            started_at="2026-01-01T00:00:00+00:00",
            ended_at="2026-01-01T00:00:03+00:00",
            last_activity_at="2026-01-01T00:00:03+00:00",
            exit_code=0,
            rows=24,
            cols=80,
        ),
        path=Path("/tmp/demo-session"),
    )
    events = [
        EventRecord(sequence=1, t_ns=0, wall_time="2026-01-01T00:00:00+00:00", type="session_start", detail={"name": "demo"}),
        EventRecord.from_bytes(
            sequence=2,
            t_ns=1_000,
            wall_time="2026-01-01T00:00:00+00:00",
            event_type="input",
            data=b"ls\n",
        ),
        EventRecord.from_bytes(
            sequence=3,
            t_ns=2_000,
            wall_time="2026-01-01T00:00:00+00:00",
            event_type="output",
            data=b"file.txt\r\n$ \x1b[0m",
        ),
    ]

    rendered = format_reconstruction(record, events)

    assert "SESSION demo [11111111]" in rendered
    assert "[2 +0.000001s] input size=3" in rendered
    assert "ls\\n" in rendered
    assert "[3 +0.000002s] output size=16" in rendered
    assert "file.txt\\r\\n$ \\x1b[0m" in rendered


def test_normalize_terminal_text_strips_ansi_and_preserves_utf8() -> None:
    text = normalize_terminal_text(b"\x1b[31mhello \xe2\x9c\x93\r\n\x1b[0m")
    assert text == "hello ✓\n"


def test_build_transcript_coalesces_chunked_io_and_strips_echo() -> None:
    events = [
        EventRecord.from_bytes(
            sequence=1,
            t_ns=1_000,
            wall_time="2026-01-01T00:00:00+00:00",
            event_type="input",
            data=b"Write ",
        ),
        EventRecord.from_bytes(
            sequence=2,
            t_ns=2_000,
            wall_time="2026-01-01T00:00:00+00:00",
            event_type="input",
            data=b"a poem\n",
        ),
        EventRecord.from_bytes(
            sequence=3,
            t_ns=3_000,
            wall_time="2026-01-01T00:00:00+00:00",
            event_type="output",
            data=b"Write a poem\r\n",
        ),
        EventRecord.from_bytes(
            sequence=4,
            t_ns=4_000,
            wall_time="2026-01-01T00:00:00+00:00",
            event_type="output",
            data=b"\x1b[32mLine 1",
        ),
        EventRecord.from_bytes(
            sequence=5,
            t_ns=5_000,
            wall_time="2026-01-01T00:00:00+00:00",
            event_type="output",
            data=" and more\nLine 2 ✓\x1b[0m".encode("utf-8"),
        ),
        EventRecord.from_bytes(
            sequence=6,
            t_ns=6_000,
            wall_time="2026-01-01T00:00:01+00:00",
            event_type="input",
            data=b"thanks\n",
        ),
    ]

    turns = build_transcript(events)

    assert [turn.role for turn in turns] == ["user", "assistant", "user"]
    assert turns[0].content == "Write a poem"
    assert turns[0].raw_event_count == 2
    assert turns[1].content == "Line 1 and more\nLine 2 ✓"
    assert turns[1].raw_event_count == 2
    assert turns[1].confidence == pytest.approx(0.7)
    assert turns[2].content == "thanks"


def test_build_transcript_preserves_multiline_chunks() -> None:
    events = [
        EventRecord.from_bytes(
            sequence=1,
            t_ns=1_000,
            wall_time="2026-01-01T00:00:00+00:00",
            event_type="input",
            data=b"first line\n",
        ),
        EventRecord.from_bytes(
            sequence=2,
            t_ns=2_000,
            wall_time="2026-01-01T00:00:00+00:00",
            event_type="input",
            data=b"second line\n",
        ),
        EventRecord.from_bytes(
            sequence=3,
            t_ns=3_000,
            wall_time="2026-01-01T00:00:00+00:00",
            event_type="output",
            data=b"first line\r\nsecond line\r\n",
        ),
        EventRecord.from_bytes(
            sequence=4,
            t_ns=4_000,
            wall_time="2026-01-01T00:00:01+00:00",
            event_type="output",
            data=b"answer line 1\r\n",
        ),
        EventRecord.from_bytes(
            sequence=5,
            t_ns=5_000,
            wall_time="2026-01-01T00:00:01+00:00",
            event_type="output",
            data=b"answer line 2\r\n",
        ),
    ]

    turns = build_transcript(events)

    assert [turn.role for turn in turns] == ["user", "assistant"]
    assert turns[0].content == "first line\nsecond line"
    assert turns[1].content == "answer line 1\nanswer line 2"


def test_build_transcript_preserves_space_only_chunks() -> None:
    events = [
        EventRecord.from_bytes(
            sequence=1,
            t_ns=1_000,
            wall_time="2026-01-01T00:00:00+00:00",
            event_type="input",
            data=b"tell",
        ),
        EventRecord.from_bytes(
            sequence=2,
            t_ns=2_000,
            wall_time="2026-01-01T00:00:00+00:00",
            event_type="input",
            data=b" ",
        ),
        EventRecord.from_bytes(
            sequence=3,
            t_ns=3_000,
            wall_time="2026-01-01T00:00:00+00:00",
            event_type="input",
            data=b"me\n",
        ),
    ]

    turns = build_transcript(events)

    assert [turn.role for turn in turns] == ["user"]
    assert turns[0].content == "tell me"
