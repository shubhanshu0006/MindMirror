"""Watch, replay, and reconstruction support for recorded sessions."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from .sessions import SessionRecord, derived_status, load_session
from .storage import EventRecord


class ReplayError(RuntimeError):
    """Raised for watch and replay failures."""


@dataclass(slots=True)
class JsonlReadResult:
    """Parsed JSONL output with partial-line awareness."""

    events: list[EventRecord]
    line_count: int
    partial: bytes | None = None


@dataclass(slots=True)
class MessageTurn:
    """Best-effort user or assistant transcript turn."""

    role: str
    content: str
    start_sequence: int
    end_sequence: int
    start_t_ns: int
    end_t_ns: int
    confidence: float
    raw_event_count: int

    def to_dict(self) -> dict[str, object]:
        return {
            "role": self.role,
            "content": self.content,
            "start_sequence": self.start_sequence,
            "end_sequence": self.end_sequence,
            "start_t_ns": self.start_t_ns,
            "end_t_ns": self.end_t_ns,
            "confidence": round(self.confidence, 2),
            "raw_event_count": self.raw_event_count,
        }


ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
ANSI_SINGLE_RE = re.compile(r"\x1b[@-_]")
CONTROL_TRANSLATION = {
    ord("\x00"): None,
    ord("\x01"): None,
    ord("\x02"): None,
    ord("\x03"): None,
    ord("\x04"): None,
    ord("\x05"): None,
    ord("\x06"): None,
    ord("\x07"): None,
    ord("\x08"): None,
    ord("\x0b"): None,
    ord("\x0c"): None,
    ord("\x0e"): None,
    ord("\x0f"): None,
    ord("\x10"): None,
    ord("\x11"): None,
    ord("\x12"): None,
    ord("\x13"): None,
    ord("\x14"): None,
    ord("\x15"): None,
    ord("\x16"): None,
    ord("\x17"): None,
    ord("\x18"): None,
    ord("\x19"): None,
    ord("\x1a"): None,
    ord("\x1b"): None,
    ord("\x1c"): None,
    ord("\x1d"): None,
    ord("\x1e"): None,
    ord("\x1f"): None,
    ord("\x7f"): None,
}


def parse_jsonl_chunk(
    data: bytes,
    *,
    tolerate_partial: bool,
    start_line: int = 1,
) -> JsonlReadResult:
    """Parse newline-delimited JSON, optionally tolerating a trailing partial line."""

    events: list[EventRecord] = []
    partial: bytes | None = None
    line_count = 0
    lines = data.splitlines(keepends=True)
    for offset, raw_line in enumerate(lines, start=start_line):
        line_count += 1
        if raw_line.endswith(b"\n"):
            line = raw_line[:-1]
        else:
            if tolerate_partial:
                partial = raw_line
                break
            raise ReplayError(f"Malformed JSONL line {offset}: missing trailing newline")
        if not line.strip():
            continue
        try:
            payload = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ReplayError(f"Malformed JSONL line {offset}: {exc}") from exc
        if not isinstance(payload, dict):
            raise ReplayError(f"Malformed JSONL line {offset}: expected JSON object")
        try:
            events.append(EventRecord.from_dict(payload))
        except Exception as exc:
            raise ReplayError(f"Malformed event on line {offset}: {exc}") from exc
    return JsonlReadResult(events=events, line_count=line_count, partial=partial)


def iter_events(path: Path) -> Iterator[EventRecord]:
    """Iterate all events in a completed JSONL file."""

    if not path.exists():
        return iter(())
    data = path.read_bytes()
    result = parse_jsonl_chunk(data, tolerate_partial=False)
    return iter(result.events)


def read_events(path: Path, *, tolerate_partial: bool) -> list[EventRecord]:
    """Read all events from JSONL storage."""

    if not path.exists():
        return []
    data = path.read_bytes()
    result = parse_jsonl_chunk(data, tolerate_partial=tolerate_partial)
    return result.events


def escape_terminal_bytes(data: bytes) -> str:
    """Render terminal byte streams safely without executing control codes."""

    chunks: list[str] = []
    for value in data:
        if value == 0x09:
            chunks.append(r"\t")
        elif value == 0x0A:
            chunks.append(r"\n")
        elif value == 0x0D:
            chunks.append(r"\r")
        elif value == 0x5C:
            chunks.append(r"\\")
        elif 0x20 <= value <= 0x7E:
            chunks.append(chr(value))
        else:
            chunks.append(f"\\x{value:02x}")
    return "".join(chunks)


def normalize_terminal_text(data: bytes) -> str:
    """Decode terminal bytes into best-effort readable text."""

    text = data.decode("utf-8", errors="replace")
    text = ANSI_OSC_RE.sub("", text)
    text = ANSI_CSI_RE.sub("", text)
    text = ANSI_SINGLE_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.translate(CONTROL_TRANSLATION)
    if text == "":
        return ""
    return text


def _clean_turn_content(text: str) -> str:
    """Trim noisy outer line breaks while preserving internal structure."""

    lines = [line.rstrip() for line in text.strip("\n").split("\n")]
    cleaned = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", cleaned)


def _append_turn_text(turn: MessageTurn, text: str, event: EventRecord) -> None:
    turn.content += text
    turn.end_sequence = event.sequence
    turn.end_t_ns = event.t_ns
    turn.raw_event_count += 1


def _consume_prefix(text: str, prefix: str | None) -> tuple[str, str | None, bool]:
    """Consume a progressively echoed prefix from an output chunk."""

    if not prefix:
        return text, None, False

    max_match = min(len(text), len(prefix))
    matched = 0
    while matched < max_match and text[matched] == prefix[matched]:
        matched += 1

    if matched == 0:
        return text, None, False

    remaining_text = text[matched:]
    remaining_prefix = prefix[matched:] or None
    if remaining_prefix is None:
        remaining_text = remaining_text.lstrip("\n")
    return remaining_text, remaining_prefix, True


def _looks_like_local_echo(
    turn: MessageTurn,
    previous: MessageTurn | None,
    following: MessageTurn | None,
) -> bool:
    """Detect tiny assistant turns that are most likely prompt-field echo."""

    if turn.role != "assistant" or previous is None or following is None:
        return False
    if previous.role != "user" or following.role != "user":
        return False

    compact = turn.content.strip()
    if not compact or len(compact) > 4:
        return False

    if previous.content.endswith(compact):
        return True
    if following.content.startswith(compact):
        return True
    return compact in (previous.content + following.content)


def _merge_turns(left: MessageTurn, right: MessageTurn) -> MessageTurn:
    """Merge two turns with the same role."""

    return MessageTurn(
        role=left.role,
        content=left.content + right.content,
        start_sequence=left.start_sequence,
        end_sequence=right.end_sequence,
        start_t_ns=left.start_t_ns,
        end_t_ns=right.end_t_ns,
        confidence=min(left.confidence, right.confidence),
        raw_event_count=left.raw_event_count + right.raw_event_count,
    )


def _squash_local_echo(turns: list[MessageTurn]) -> list[MessageTurn]:
    """Merge user fragments that were split by prompt-field echo."""

    squashed: list[MessageTurn] = []
    index = 0
    while index < len(turns):
        current = turns[index]
        previous = squashed[-1] if squashed else None
        following = turns[index + 1] if index + 1 < len(turns) else None
        if _looks_like_local_echo(current, previous, following):
            squashed[-1] = _merge_turns(previous, following)
            index += 2
            continue
        squashed.append(current)
        index += 1
    return squashed


def build_transcript(events: list[EventRecord]) -> list[MessageTurn]:
    """Infer user/assistant turns from terminal input and output events."""

    turns: list[MessageTurn] = []
    pending_echo: str | None = None
    stripped_echo_for_turn = False
    echo_user_turn_index: int | None = None

    for event in events:
        if event.type not in {"input", "output"}:
            continue

        text = normalize_terminal_text(event.decode_bytes())
        if not text:
            continue

        if event.type == "input":
            pending_echo = None
            stripped_echo_for_turn = False
            if turns and turns[-1].role == "user":
                _append_turn_text(turns[-1], text, event)
            else:
                turns.append(
                    MessageTurn(
                        role="user",
                        content=text,
                        start_sequence=event.sequence,
                        end_sequence=event.sequence,
                        start_t_ns=event.t_ns,
                        end_t_ns=event.t_ns,
                        confidence=0.95,
                        raw_event_count=1,
                    )
                )
            echo_user_turn_index = len(turns) - 1
            continue

        prior_user = None
        prior_user_index = None
        if turns:
            if turns[-1].role == "user":
                prior_user = turns[-1]
                prior_user_index = len(turns) - 1
            elif len(turns) >= 2 and turns[-1].role == "assistant" and turns[-2].role == "user":
                prior_user = turns[-2]
                prior_user_index = len(turns) - 2

        if (
            prior_user is not None
            and prior_user_index == echo_user_turn_index
            and (not turns or turns[-1].role != "assistant")
            and pending_echo is None
        ):
            pending_echo = prior_user.content
            stripped_echo_for_turn = False

        if pending_echo is not None:
            text, pending_echo, stripped = _consume_prefix(text, pending_echo)
            stripped_echo_for_turn = stripped_echo_for_turn or stripped
            if pending_echo is None:
                echo_user_turn_index = None
            if not text:
                continue

        if turns and turns[-1].role == "assistant":
            _append_turn_text(turns[-1], text, event)
            continue

        confidence = 0.8 if prior_user is not None else 0.45
        if stripped_echo_for_turn:
            confidence -= 0.1
        turns.append(
            MessageTurn(
                role="assistant",
                content=text,
                start_sequence=event.sequence,
                end_sequence=event.sequence,
                start_t_ns=event.t_ns,
                end_t_ns=event.t_ns,
                confidence=confidence,
                raw_event_count=1,
            )
        )
        stripped_echo_for_turn = False

    turns = _squash_local_echo(turns)
    cleaned_turns: list[MessageTurn] = []
    for turn in turns:
        turn.content = _clean_turn_content(turn.content)
        if turn.content:
            cleaned_turns.append(turn)
    return cleaned_turns


def format_transcript(turns: list[MessageTurn]) -> str:
    """Render inferred transcript turns in a readable form."""

    lines: list[str] = []
    for index, turn in enumerate(turns, start=1):
        lines.append(
            f"[{index}] {turn.role} confidence={turn.confidence:.2f} "
            f"events={turn.raw_event_count} seq={turn.start_sequence}-{turn.end_sequence}"
        )
        lines.append(turn.content)
        lines.append("")
    return "\n".join(lines)


def build_transcript_payload(record: SessionRecord, turns: list[MessageTurn]) -> dict[str, object]:
    """Build a JSON-serializable transcript payload."""

    return {
        "session": {
            "id": record.meta.id,
            "name": record.meta.name,
            "status": derived_status(record.meta),
            "cwd": record.meta.cwd,
            "command": record.meta.command,
            "started_at": record.meta.started_at,
            "ended_at": record.meta.ended_at,
        },
        "turns": [turn.to_dict() for turn in turns],
    }


def _format_detail(detail: dict[str, object] | None) -> str:
    if not detail:
        return ""
    parts = [f"{key}={detail[key]!r}" for key in sorted(detail)]
    return " " + " ".join(parts)


def format_reconstruction(record: SessionRecord, events: list[EventRecord]) -> str:
    """Build a readable reconstruction of the full recorded session."""

    meta = record.meta
    command = " ".join(meta.command) if meta.command else ""
    lines = [
        f"SESSION {meta.name} [{meta.id[:8]}]",
        f"status: {derived_status(meta)}",
        f"cwd: {meta.cwd}",
        f"command: {command}",
        f"started_at: {meta.started_at}",
        f"ended_at: {meta.ended_at or '-'}",
        "",
    ]
    for event in events:
        offset = event.t_ns / 1_000_000_000
        if event.type in {"input", "output"}:
            payload = event.decode_bytes()
            lines.append(
                f"[{event.sequence} +{offset:0.6f}s] {event.type} size={event.size}"
            )
            lines.append(escape_terminal_bytes(payload))
        else:
            lines.append(
                f"[{event.sequence} +{offset:0.6f}s] {event.type}{_format_detail(event.detail)}"
            )
        lines.append("")
    return "\n".join(lines)


def replay_output(record: SessionRecord, *, speed: float, no_timing: bool) -> int:
    """Replay recorded output to stdout."""

    if speed <= 0:
        raise ReplayError("Replay speed must be greater than zero")
    output_events = [event for event in iter_events(record.events_path) if event.type == "output"]
    stdout_fd = sys.stdout.fileno()
    last_t_ns: int | None = None
    for event in output_events:
        if not no_timing and last_t_ns is not None:
            delay = max(0.0, (event.t_ns - last_t_ns) / 1_000_000_000 / speed)
            time.sleep(delay)
        os.write(stdout_fd, event.decode_bytes())
        last_t_ns = event.t_ns
    return 0


def reconstruct_session(record: SessionRecord) -> int:
    """Render the full recorded session as a readable timeline."""

    text = format_reconstruction(record, read_events(record.events_path, tolerate_partial=True))
    sys.stdout.write(text)
    if not text.endswith("\n"):
        sys.stdout.write("\n")
    return 0


def transcript_session(record: SessionRecord, *, output_format: str) -> int:
    """Render an inferred transcript for a recorded session."""

    turns = build_transcript(read_events(record.events_path, tolerate_partial=True))
    if output_format == "json":
        sys.stdout.write(json.dumps(build_transcript_payload(record, turns), indent=2))
        sys.stdout.write("\n")
        return 0
    if output_format == "text":
        text = format_transcript(turns)
        sys.stdout.write(text)
        if text and not text.endswith("\n"):
            sys.stdout.write("\n")
        return 0
    raise ReplayError(f"Unsupported transcript format: {output_format}")


def watch_output(record: SessionRecord, *, from_end: bool) -> int:
    """Follow output events from a live or completed session."""

    events_path = record.events_path
    if not events_path.exists():
        raise ReplayError(f"Missing events file: {events_path}")

    stdout_fd = sys.stdout.fileno()
    line_no = 1
    partial = b""
    with events_path.open("rb") as handle:
        if from_end:
            handle.seek(0, os.SEEK_END)
        while True:
            chunk = handle.read()
            if chunk:
                parsed = parse_jsonl_chunk(partial + chunk, tolerate_partial=True, start_line=line_no)
                partial = parsed.partial or b""
                line_no += parsed.line_count
                for event in parsed.events:
                    if event.type == "output":
                        os.write(stdout_fd, event.decode_bytes())
                continue

            current = load_session(record.path)
            status = derived_status(current.meta)
            if status not in {"starting", "active"}:
                break
            time.sleep(0.1)
    return 0
