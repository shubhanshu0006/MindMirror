"""Command-line interface for codexrec."""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
from pathlib import Path

from .analysis import AnalysisError, analyze_session_record, format_analysis_report
from .recorder import PtyRecorder, RecorderError
from .replay import ReplayError, reconstruct_session, replay_output, transcript_session, watch_output
from .sessions import (
    ACTIVE_STATUSES,
    ResolvedSession,
    SessionError,
    SessionRecord,
    derived_status,
    format_command,
    format_duration,
    iter_sessions,
    resolve_session,
    safe_read_proc_cmdline,
)
from .ui import serve_dashboard


def build_parser() -> argparse.ArgumentParser:
    """Create the top-level argument parser."""

    parser = argparse.ArgumentParser(prog="codexrec")
    subparsers = parser.add_subparsers(dest="command_name", required=True)

    start_parser = subparsers.add_parser("start", help="Start a recorded session")
    start_parser.add_argument("name")
    start_parser.add_argument("command", nargs=argparse.REMAINDER)
    start_parser.set_defaults(func=cmd_start)

    list_parser = subparsers.add_parser("list", help="List recorded sessions")
    list_parser.set_defaults(func=cmd_list)

    watch_parser = subparsers.add_parser("watch", help="Watch recorded output")
    watch_parser.add_argument("session")
    watch_parser.add_argument("--from-end", action="store_true")
    watch_parser.set_defaults(func=cmd_watch)

    replay_parser = subparsers.add_parser("replay", help="Replay recorded output")
    replay_parser.add_argument("session")
    replay_parser.add_argument("--speed", type=float, default=1.0)
    replay_parser.add_argument("--no-timing", action="store_true")
    replay_parser.set_defaults(func=cmd_replay)

    reconstruct_parser = subparsers.add_parser("reconstruct", help="Reconstruct the full recorded session")
    reconstruct_parser.add_argument("session")
    reconstruct_parser.set_defaults(func=cmd_reconstruct)

    transcript_parser = subparsers.add_parser("transcript", help="Infer user/assistant transcript turns")
    transcript_parser.add_argument("session")
    transcript_parser.add_argument("--format", choices=("text", "json"), default="text")
    transcript_parser.set_defaults(func=cmd_transcript)

    analyze_parser = subparsers.add_parser("analyze", help="Send a recorded session to AI for analysis")
    analyze_parser.add_argument("session")
    analyze_parser.add_argument("--model", default=None)
    analyze_parser.add_argument("--json", action="store_true")
    analyze_parser.set_defaults(func=cmd_analyze)

    dashboard_parser = subparsers.add_parser("dashboard", help="Open a local dashboard for recorded sessions")
    dashboard_parser.add_argument("--host", default="127.0.0.1")
    dashboard_parser.add_argument("--port", type=int, default=8765)
    dashboard_parser.set_defaults(func=cmd_dashboard)

    stop_parser = subparsers.add_parser("stop", help="Stop a running session")
    stop_parser.add_argument("session")
    stop_parser.set_defaults(func=cmd_stop)

    return parser


def parse_start_command(values: list[str]) -> list[str] | None:
    """Normalize start command syntax."""

    if not values:
        return None
    if values[0] == "--":
        if len(values) == 1:
            raise SessionError("Missing command after '--'")
        return values[1:]
    return values


def render_table(records: list[SessionRecord]) -> str:
    """Render a plain-text session table."""

    headers = ["NAME", "ID", "STATUS", "STARTED", "DURATION", "LAST ACTIVITY", "CWD", "COMMAND"]
    rows: list[list[str]] = []
    sorted_records = sorted(records, key=lambda record: (derived_status(record.meta) not in ACTIVE_STATUSES, record.meta.started_at), reverse=False)
    sorted_records.sort(key=lambda record: record.meta.started_at, reverse=True)
    sorted_records.sort(key=lambda record: derived_status(record.meta) not in ACTIVE_STATUSES)
    for record in sorted_records:
        meta = record.meta
        status = derived_status(meta)
        rows.append(
            [
                meta.name,
                meta.id[:8],
                status,
                meta.started_at,
                format_duration(meta.started_at, meta.ended_at),
                meta.last_activity_at,
                meta.cwd,
                format_command(meta.command),
            ]
        )
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(header.ljust(widths[index]) for index, header in enumerate(headers))]
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)))
    return "\n".join(lines)


def cmd_start(args: argparse.Namespace) -> int:
    """Handle codexrec start."""

    command = parse_start_command(args.command)
    recorder = PtyRecorder(name=args.name, command=command, cwd=Path.cwd())
    return recorder.run()


def cmd_list(_args: argparse.Namespace) -> int:
    """Handle codexrec list."""

    records = iter_sessions()
    if not records:
        print("No recorded sessions found")
        return 0
    print(render_table(records))
    return 0


def _resolve_with_note(identifier: str) -> ResolvedSession:
    result = resolve_session(identifier)
    if result.note:
        print(result.note, file=sys.stderr)
    return result


def cmd_watch(args: argparse.Namespace) -> int:
    """Handle codexrec watch."""

    resolved = _resolve_with_note(args.session)
    return watch_output(resolved.record, from_end=args.from_end)


def cmd_replay(args: argparse.Namespace) -> int:
    """Handle codexrec replay."""

    resolved = _resolve_with_note(args.session)
    return replay_output(resolved.record, speed=args.speed, no_timing=args.no_timing)


def cmd_reconstruct(args: argparse.Namespace) -> int:
    """Handle codexrec reconstruct."""

    resolved = _resolve_with_note(args.session)
    return reconstruct_session(resolved.record)


def cmd_transcript(args: argparse.Namespace) -> int:
    """Handle codexrec transcript."""

    resolved = _resolve_with_note(args.session)
    return transcript_session(resolved.record, output_format=args.format)


def cmd_analyze(args: argparse.Namespace) -> int:
    """Handle codexrec analyze."""

    resolved = _resolve_with_note(args.session)
    result = analyze_session_record(resolved.record, model=args.model)
    if args.json:
        sys.stdout.write(json.dumps(result.to_dict(), indent=2))
        sys.stdout.write("\n")
        return 0
    sys.stdout.write(format_analysis_report(result))
    return 0


def cmd_dashboard(args: argparse.Namespace) -> int:
    """Handle codexrec dashboard."""

    return serve_dashboard(host=args.host, port=args.port)


def _signal_pid_if_matches(pid: int | None, expected_fragment: str, sig: int) -> bool:
    if pid is None or pid <= 0:
        return False
    cmdline = safe_read_proc_cmdline(pid)
    if cmdline is None or expected_fragment not in cmdline:
        return False
    os.kill(pid, sig)
    return True


def cmd_stop(args: argparse.Namespace) -> int:
    """Handle codexrec stop."""

    resolved = _resolve_with_note(args.session)
    meta = resolved.record.meta
    status = derived_status(meta)
    if status not in ACTIVE_STATUSES:
        raise SessionError(f"Session is not active: {meta.name} ({status})")

    recorder_fragment = meta.command[0].split("/")[-1] if meta.command else ""
    if _signal_pid_if_matches(meta.recorder_pid, "codexrec", signal.SIGTERM):
        print(f"Sent SIGTERM to recorder PID {meta.recorder_pid} for session {meta.name}")
        return 0
    if _signal_pid_if_matches(meta.child_pid, recorder_fragment, signal.SIGTERM):
        print(f"Sent SIGTERM to child PID {meta.child_pid} for session {meta.name}")
        return 0
    raise SessionError("Unable to signal recorder or child safely; process may have already exited")


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""

    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (SessionError, RecorderError, ReplayError, AnalysisError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
