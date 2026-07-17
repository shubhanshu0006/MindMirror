from __future__ import annotations

import pytest

from codexrec.cli import build_parser, parse_start_command
from codexrec.sessions import SessionError


def test_parse_start_command_without_child() -> None:
    assert parse_start_command([]) is None


def test_parse_start_command_with_separator() -> None:
    assert parse_start_command(["--", "codex"]) == ["codex"]


def test_parse_start_command_accepts_argparse_remainder_shape() -> None:
    assert parse_start_command(["codex"]) == ["codex"]


def test_parse_start_command_requires_command_after_separator() -> None:
    with pytest.raises(SessionError):
        parse_start_command(["--"])


def test_argument_parsing_for_replay() -> None:
    parser = build_parser()
    args = parser.parse_args(["replay", "demo", "--speed", "2", "--no-timing"])
    assert args.session == "demo"
    assert args.speed == 2.0
    assert args.no_timing is True


def test_argument_parsing_for_reconstruct() -> None:
    parser = build_parser()
    args = parser.parse_args(["reconstruct", "demo"])
    assert args.session == "demo"


def test_argument_parsing_for_transcript_json() -> None:
    parser = build_parser()
    args = parser.parse_args(["transcript", "demo", "--format", "json"])
    assert args.session == "demo"
    assert args.format == "json"


def test_argument_parsing_for_analyze_json() -> None:
    parser = build_parser()
    args = parser.parse_args(["analyze", "demo", "--model", "gpt-5.6", "--json"])
    assert args.session == "demo"
    assert args.model == "gpt-5.6"
    assert args.json is True


def test_argument_parsing_for_dashboard() -> None:
    parser = build_parser()
    args = parser.parse_args(["dashboard", "--host", "0.0.0.0", "--port", "9000"])
    assert args.host == "0.0.0.0"
    assert args.port == 9000
