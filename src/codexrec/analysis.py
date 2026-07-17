"""AI-assisted analysis of recorded sessions."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any
from urllib import error, request

from .replay import MessageTurn, build_transcript, read_events
from .sessions import SessionError, SessionRecord, derived_status, resolve_session

DEFAULT_ANALYSIS_MODEL = "gpt-4o-mini"
DEFAULT_API_URL = "https://api.openai.com/v1/responses"
DEFAULT_MAX_TRANSCRIPT_CHARS = 28000
DEFAULT_MIN_CONFIDENCE = 0.6

API_KEY_ENV = "OPENAI_API_KEY"
MODEL_ENV = "OPENAI_MODEL"
API_URL_ENV = "OPENAI_BASE_URL"

SECRET_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgho_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bghu_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._=-]{16,}\b", re.IGNORECASE),
]


@dataclass(slots=True)
class PromptImprovement:
    """One prompt-improvement recommendation from the model."""

    issue: str
    evidence: str
    better_prompt: str


@dataclass(slots=True)
class SuspiciousActivity:
    """One suspicious activity note from the model."""

    label: str
    severity: str
    evidence: str
    explanation: str


@dataclass(slots=True)
class ConversationRepairPoint:
    """One point where the conversation needed repair."""

    issue: str
    evidence: str
    suggested_repair: str


@dataclass(slots=True)
class ApparentResolution:
    """Whether the conversation appears resolved."""

    status: str
    evidence: str
    next_step: str


@dataclass(slots=True)
class SessionAnalysis:
    """Structured analysis result for one session."""

    session_id: str
    model: str
    overall_summary: str
    intended_outcome: str
    how_user_asked: str
    ai_interpretation: str
    interaction_patterns: list[str]
    prompt_improvements: list[PromptImprovement]
    conversation_repair_points: list[ConversationRepairPoint]
    apparent_resolution: ApparentResolution
    suspicious_activity: list[SuspiciousActivity]
    raw_response: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "model": self.model,
            "overall_summary": self.overall_summary,
            "intended_outcome": self.intended_outcome,
            "how_user_asked": self.how_user_asked,
            "ai_interpretation": self.ai_interpretation,
            "interaction_patterns": self.interaction_patterns,
            "prompt_improvements": [
                {
                    "issue": item.issue,
                    "evidence": item.evidence,
                    "better_prompt": item.better_prompt,
                }
                for item in self.prompt_improvements
            ],
            "conversation_repair_points": [
                {
                    "issue": item.issue,
                    "evidence": item.evidence,
                    "suggested_repair": item.suggested_repair,
                }
                for item in self.conversation_repair_points
            ],
            "apparent_resolution": {
                "status": self.apparent_resolution.status,
                "evidence": self.apparent_resolution.evidence,
                "next_step": self.apparent_resolution.next_step,
            },
            "suspicious_activity": [
                {
                    "label": item.label,
                    "severity": item.severity,
                    "evidence": item.evidence,
                    "explanation": item.explanation,
                }
                for item in self.suspicious_activity
            ],
        }


@dataclass(slots=True)
class EventStats:
    """Aggregate counts for a session event stream."""

    total_events: int
    input_events: int
    output_events: int
    input_bytes: int
    output_bytes: int
    other_event_counts: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_events": self.total_events,
            "input_events": self.input_events,
            "output_events": self.output_events,
            "input_bytes": self.input_bytes,
            "output_bytes": self.output_bytes,
            "other_event_counts": self.other_event_counts,
        }


ANALYSIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "overall_summary": {"type": "string"},
        "intended_outcome": {"type": "string"},
        "how_user_asked": {"type": "string"},
        "ai_interpretation": {"type": "string"},
        "interaction_patterns": {
            "type": "array",
            "items": {"type": "string"},
        },
        "prompt_improvements": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "issue": {"type": "string"},
                    "evidence": {"type": "string"},
                    "better_prompt": {"type": "string"},
                },
                "required": ["issue", "evidence", "better_prompt"],
                "additionalProperties": False,
            },
        },
        "conversation_repair_points": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "issue": {"type": "string"},
                    "evidence": {"type": "string"},
                    "suggested_repair": {"type": "string"},
                },
                "required": ["issue", "evidence", "suggested_repair"],
                "additionalProperties": False,
            },
        },
        "apparent_resolution": {
            "type": "object",
            "properties": {
                "status": {"type": "string"},
                "evidence": {"type": "string"},
                "next_step": {"type": "string"},
            },
            "required": ["status", "evidence", "next_step"],
            "additionalProperties": False,
        },
        "suspicious_activity": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "severity": {"type": "string"},
                    "evidence": {"type": "string"},
                    "explanation": {"type": "string"},
                },
                "required": ["label", "severity", "evidence", "explanation"],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "overall_summary",
        "intended_outcome",
        "how_user_asked",
        "ai_interpretation",
        "interaction_patterns",
        "prompt_improvements",
        "conversation_repair_points",
        "apparent_resolution",
        "suspicious_activity",
    ],
    "additionalProperties": False,
}


ANALYSIS_INSTRUCTIONS = """You analyze terminal session transcripts from an AI-assisted coding workflow.

Your job:
1. Infer the user's intended outcome.
2. Evaluate how the user asked for it, including clarity, constraints, and phrasing quality.
3. Explain how the AI appears to have interpreted the request.
4. Identify where the conversation needed repair, including weak AI responses or follow-up opportunities.
5. Judge whether the conversation reached an apparent resolution.
6. Note suspicious or risky terminal activity only when the evidence is concrete.
7. Ignore startup UI noise, spinner fragments, or low-confidence transcript artifacts when possible.
8. Be conservative. If evidence is weak, do not invent certainty or risk.

Output requirements:
- overall_summary: short paragraph
- intended_outcome: what the user appears to have wanted
- how_user_asked: assess the quality of the user's phrasing without over-penalizing minor typos
- ai_interpretation: what the AI appears to have understood and optimized for
- interaction_patterns: 2-6 concise bullets as strings
- prompt_improvements: concrete, evidence-based suggestions with a rewritten better prompt only when a better prompt would materially help
- conversation_repair_points: places where the interaction should have been repaired, whether by the user or the AI
- apparent_resolution: whether the session appears resolved, partially resolved, unresolved, or unclear; include evidence and the most useful next step
- suspicious_activity: only real concerns such as secrets, risky commands, repeated failures, or unusual terminal behavior; return an empty array when nothing stands out
"""


class AnalysisError(RuntimeError):
    """Raised for AI analysis failures."""


def redact_text(text: str) -> str:
    """Redact likely credentials before sending data to a model."""

    redacted = text
    for pattern in SECRET_PATTERNS:
        redacted = pattern.sub("[REDACTED_SECRET]", redacted)
    return redacted


def collect_event_stats(record: SessionRecord) -> EventStats:
    """Summarize event counts and byte totals for one session."""

    total_events = 0
    input_events = 0
    output_events = 0
    input_bytes = 0
    output_bytes = 0
    other: dict[str, int] = {}

    for event in read_events(record.events_path, tolerate_partial=True):
        total_events += 1
        if event.type == "input":
            input_events += 1
            input_bytes += int(event.size or 0)
        elif event.type == "output":
            output_events += 1
            output_bytes += int(event.size or 0)
        else:
            other[event.type] = other.get(event.type, 0) + 1

    return EventStats(
        total_events=total_events,
        input_events=input_events,
        output_events=output_events,
        input_bytes=input_bytes,
        output_bytes=output_bytes,
        other_event_counts=other,
    )


def _compact_turn(turn: MessageTurn, *, max_chars: int) -> dict[str, Any]:
    content = redact_text(turn.content)
    if len(content) > max_chars:
        content = content[: max_chars - 1].rstrip() + "…"
    return {
        "role": turn.role,
        "content": content,
        "confidence": round(turn.confidence, 2),
        "raw_event_count": turn.raw_event_count,
        "start_sequence": turn.start_sequence,
        "end_sequence": turn.end_sequence,
    }


def build_analysis_context(
    record: SessionRecord,
    *,
    max_transcript_chars: int = DEFAULT_MAX_TRANSCRIPT_CHARS,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
) -> dict[str, Any]:
    """Build the redacted, size-limited payload sent to the model."""

    stats = collect_event_stats(record).to_dict()
    transcript = build_transcript(read_events(record.events_path, tolerate_partial=True))
    filtered = [turn for turn in transcript if turn.confidence >= min_confidence]
    total_chars = 0
    compact_turns: list[dict[str, Any]] = []
    for turn in filtered:
        remaining = max_transcript_chars - total_chars
        if remaining <= 0:
            break
        compact = _compact_turn(turn, max_chars=max(remaining, 64))
        compact_turns.append(compact)
        total_chars += len(compact["content"])

    return {
        "session": {
            "id": record.meta.id,
            "name": record.meta.name,
            "status": derived_status(record.meta),
            "cwd": redact_text(record.meta.cwd),
            "command": [redact_text(item) for item in record.meta.command],
            "started_at": record.meta.started_at,
            "ended_at": record.meta.ended_at,
            "last_activity_at": record.meta.last_activity_at,
            "exit_code": record.meta.exit_code,
        },
        "stats": stats,
        "transcript_filters": {
            "min_confidence": min_confidence,
            "max_transcript_chars": max_transcript_chars,
            "kept_turns": len(compact_turns),
            "original_turns": len(transcript),
        },
        "transcript": compact_turns,
        "notes": [
            "Transcript turns are inferred from PTY IO and may include residual terminal UI noise.",
            "Likely secrets were redacted with pattern-based masking before this payload was prepared.",
        ],
    }


def _extract_response_text(payload: dict[str, Any]) -> str:
    output_text = payload.get("output_text")
    if isinstance(output_text, str) and output_text:
        return output_text

    for item in payload.get("output", []):
        if item.get("type") != "message":
            continue
        for part in item.get("content", []):
            if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                return part["text"]
    raise AnalysisError("OpenAI response did not contain output text")


def _request_body(model: str, context: dict[str, Any]) -> dict[str, Any]:
    return {
        "model": model,
        "store": False,
        "instructions": ANALYSIS_INSTRUCTIONS,
        "input": json.dumps(context, indent=2),
        "text": {
            "format": {
                "type": "json_schema",
                "name": "mindmirror_analysis",
                "strict": True,
                "schema": ANALYSIS_SCHEMA,
            }
        },
        "max_output_tokens": 1800,
    }


def _api_url() -> str:
    return os.environ.get(API_URL_ENV, DEFAULT_API_URL)


def _api_key() -> str:
    value = os.environ.get(API_KEY_ENV)
    if not value:
        raise AnalysisError(f"Missing {API_KEY_ENV} environment variable")
    return value


def call_openai_analysis(
    context: dict[str, Any],
    *,
    model: str,
    api_key: str | None = None,
    timeout: float = 60.0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Call the OpenAI Responses API and parse the structured result."""

    body = json.dumps(_request_body(model, context)).encode("utf-8")
    req = request.Request(
        _api_url(),
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key or _api_key()}",
        },
    )
    try:
        with request.urlopen(req, timeout=timeout) as response:
            raw = json.loads(response.read().decode("utf-8"))
    except error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise AnalysisError(f"OpenAI API error {exc.code}: {detail}") from exc
    except error.URLError as exc:
        raise AnalysisError(f"OpenAI API request failed: {exc.reason}") from exc

    response_text = _extract_response_text(raw)
    try:
        parsed = json.loads(response_text)
    except json.JSONDecodeError as exc:
        raise AnalysisError("OpenAI response was not valid JSON") from exc
    return parsed, raw


def analyze_session_record(
    record: SessionRecord,
    *,
    model: str | None = None,
    api_key: str | None = None,
    max_transcript_chars: int = DEFAULT_MAX_TRANSCRIPT_CHARS,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
) -> SessionAnalysis:
    """Build context, send it to the model, and return structured results."""

    target_model = model or os.environ.get(MODEL_ENV, DEFAULT_ANALYSIS_MODEL)
    context = build_analysis_context(
        record,
        max_transcript_chars=max_transcript_chars,
        min_confidence=min_confidence,
    )
    parsed, raw = call_openai_analysis(context, model=target_model, api_key=api_key)
    return SessionAnalysis(
        session_id=record.meta.id,
        model=target_model,
        overall_summary=str(parsed["overall_summary"]),
        intended_outcome=str(parsed["intended_outcome"]),
        how_user_asked=str(parsed["how_user_asked"]),
        ai_interpretation=str(parsed["ai_interpretation"]),
        interaction_patterns=[str(item) for item in parsed["interaction_patterns"]],
        prompt_improvements=[
            PromptImprovement(
                issue=str(item["issue"]),
                evidence=str(item["evidence"]),
                better_prompt=str(item["better_prompt"]),
            )
            for item in parsed["prompt_improvements"]
        ],
        conversation_repair_points=[
            ConversationRepairPoint(
                issue=str(item["issue"]),
                evidence=str(item["evidence"]),
                suggested_repair=str(item["suggested_repair"]),
            )
            for item in parsed["conversation_repair_points"]
        ],
        apparent_resolution=ApparentResolution(
            status=str(parsed["apparent_resolution"]["status"]),
            evidence=str(parsed["apparent_resolution"]["evidence"]),
            next_step=str(parsed["apparent_resolution"]["next_step"]),
        ),
        suspicious_activity=[
            SuspiciousActivity(
                label=str(item["label"]),
                severity=str(item["severity"]),
                evidence=str(item["evidence"]),
                explanation=str(item["explanation"]),
            )
            for item in parsed["suspicious_activity"]
        ],
        raw_response=raw,
    )


def format_analysis_report(result: SessionAnalysis) -> str:
    """Render a readable CLI report."""

    lines = [
        f"Session analysis for {result.session_id[:8]} using {result.model}",
        "",
        "Summary",
        result.overall_summary,
        "",
        "User's intended outcome",
        result.intended_outcome,
        "",
        "How the user asked",
        result.how_user_asked,
        "",
        "How the AI interpreted it",
        result.ai_interpretation,
        "",
        "Interaction patterns",
    ]
    if result.interaction_patterns:
        lines.extend(f"- {item}" for item in result.interaction_patterns)
    else:
        lines.append("- None noted")

    lines.extend(["", "Prompt improvements"])
    if result.prompt_improvements:
        for index, item in enumerate(result.prompt_improvements, start=1):
            lines.extend(
                [
                    f"{index}. Issue: {item.issue}",
                    f"   Evidence: {item.evidence}",
                    f"   Better prompt: {item.better_prompt}",
                ]
            )
    else:
        lines.append("None.")

    lines.extend(["", "Where the conversation needed repair"])
    if result.conversation_repair_points:
        for index, item in enumerate(result.conversation_repair_points, start=1):
            lines.extend(
                [
                    f"{index}. Issue: {item.issue}",
                    f"   Evidence: {item.evidence}",
                    f"   Suggested repair: {item.suggested_repair}",
                ]
            )
    else:
        lines.append("None.")

    lines.extend(["", "Apparent resolution"])
    lines.extend(
        [
            f"Status: {result.apparent_resolution.status}",
            f"Evidence: {result.apparent_resolution.evidence}",
            f"Next step: {result.apparent_resolution.next_step}",
        ]
    )

    lines.extend(["", "Suspicious activity"])
    if result.suspicious_activity:
        for index, item in enumerate(result.suspicious_activity, start=1):
            lines.extend(
                [
                    f"{index}. {item.label} [{item.severity}]",
                    f"   Evidence: {item.evidence}",
                    f"   Why it matters: {item.explanation}",
                ]
            )
    else:
        lines.append("None.")

    return "\n".join(lines) + "\n"


def analyze_session_identifier(identifier: str, *, model: str | None = None) -> SessionAnalysis:
    """Resolve and analyze one session by identifier."""

    try:
        resolved = resolve_session(identifier)
    except SessionError as exc:
        raise AnalysisError(str(exc)) from exc
    return analyze_session_record(resolved.record, model=model)
