# codexrec

`codexrec` is a Linux-first Python MVP for recording named interactive terminal sessions, especially sessions running the Codex CLI. It wraps a child process in a pseudo-terminal, preserves normal interactive terminal behavior, and records user input bytes separately from child output bytes.

## Privacy Warning

`codexrec` records raw terminal input and output. Recordings may contain:

- API keys
- passwords
- access tokens
- source code
- customer information
- environment values
- internal URLs
- pasted secrets

Recordings are stored locally only. `codexrec` does not upload data and does not include telemetry.

## Git And Publishing

The source repository is intended to be safe to publish after normal review, but there are a few boundaries to understand:

- Recorded sessions are not stored in the repository. They live under your local state directory.
- `OPENAI_API_KEY` can be supplied through the shell environment for CLI and dashboard analysis runs.
- If you paste an OpenAI API key into the dashboard UI, that value is stored in your browser's local storage on that machine, not in the repository.
- The repository now ignores common local-only artifacts such as virtual environments, test caches, bytecode, and local Codex metadata.

Before pushing, still review what is staged:

```bash
git status
git diff --cached
```

## Requirements

- Linux
- Python 3.11 or newer
- An interactive terminal for `codexrec start`

The MVP intentionally does not support macOS or Windows.

## Installation

Create a virtual environment and install in editable mode:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Usage

Record Codex directly:

```bash
codexrec start checkout-refactor -- codex
```

Record a shell session:

```bash
codexrec start shell-debug
```

Other commands:

```bash
codexrec list
codexrec watch checkout-refactor
codexrec replay checkout-refactor --speed 4
codexrec reconstruct checkout-refactor
codexrec transcript checkout-refactor --format json
codexrec analyze checkout-refactor
codexrec dashboard
codexrec stop checkout-refactor
```

## Recording Location

Sessions are stored in:

```text
$XDG_STATE_HOME/codexrec/sessions/
```

If `XDG_STATE_HOME` is unset, `codexrec` uses:

```text
~/.local/state/codexrec/sessions/
```

Each session gets its own directory:

```text
sessions/
└── <timestamp>-<sanitized-name>-<short-id>/
    ├── meta.json
    └── events.jsonl
```

Directories are created with `0700` permissions where practical. Files are created with `0600` permissions where practical.

## Commands

```bash
codexrec start <name> [-- <command>...]
codexrec list
codexrec watch <name-or-id> [--from-end]
codexrec replay <name-or-id> [--speed N] [--no-timing]
codexrec reconstruct <name-or-id>
codexrec transcript <name-or-id> [--format text|json]
codexrec analyze <name-or-id> [--model MODEL] [--json]
codexrec dashboard [--host HOST] [--port PORT]
codexrec stop <name-or-id>
```

For AI analysis, set an API key first:

```bash
export OPENAI_API_KEY=...
```

Then run:

```bash
codexrec analyze checkout-refactor
```

The dashboard can also trigger analysis from the session detail view when `OPENAI_API_KEY` is present in the dashboard process environment.
It also includes fields where you can paste an API key and override the analysis model per request without restarting the dashboard server.

Analysis requests send a redacted, size-limited transcript payload to the OpenAI Responses API. Raw local recordings remain unchanged on disk.

## Metadata Format

Each recording stores `meta.json` with fields like:

```json
{
  "schema_version": 1,
  "id": "full UUID",
  "name": "checkout-refactor",
  "status": "active",
  "cwd": "/absolute/path",
  "command": ["codex"],
  "recorder_pid": 1234,
  "child_pid": 1235,
  "started_at": "2026-07-13T12:00:00.000000+00:00",
  "ended_at": null,
  "last_activity_at": "2026-07-13T12:00:05.000000+00:00",
  "exit_code": null,
  "rows": 40,
  "cols": 120
}
```

Supported statuses:

- `starting`
- `active`
- `finished`
- `failed`
- `stopped`
- `stale`

`codexrec list` derives `stale` when a session claims to be active but the recorder PID no longer exists.

## Event Format

Terminal events are stored in `events.jsonl` as newline-delimited JSON. Each event includes:

```json
{
  "schema_version": 1,
  "sequence": 1,
  "t_ns": 123456789,
  "wall_time": "2026-07-13T12:00:00.000100+00:00",
  "type": "input"
}
```

Input and output bytes are stored as base64:

```json
{
  "schema_version": 1,
  "sequence": 7,
  "t_ns": 18292011,
  "wall_time": "2026-07-13T12:00:00.018292+00:00",
  "type": "output",
  "data_b64": "Y29kZXgK",
  "size": 6
}
```

Event types in this MVP:

- `session_start`
- `process_start`
- `input`
- `output`
- `resize`
- `signal`
- `process_exit`
- `session_end`
- `error`

## Known Limitations

- Linux-only MVP
- No background daemon
- No SQLite index
- No session attachment
- `stop` is PID-based and cannot fully eliminate PID reuse races
- `watch` prints recorded output bytes only by default
- `replay` replays output bytes only and does not reconstruct semantic Codex messages
- `reconstruct` renders a readable full-event timeline, not a terminal-emulator-perfect screen replay
- `transcript` infers user/assistant turns heuristically from PTY input/output and may still include terminal UI noise
- `dashboard` starts a local read-only web UI over your recorded sessions and inferred transcript turns
- `analyze` sends a redacted, size-limited transcript payload to the OpenAI Responses API for prompt-improvement and suspicious-activity analysis
- Raw recordings on disk are not redacted
- No multiple-writer coordination

## Development

Run tests:

```bash
pytest
```

Or with the standard module entrypoint:

```bash
python -m pytest
```

Basic smoke flow:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
codexrec start demo -- /bin/bash
```
