"""Local dashboard UI for recorded sessions."""

from __future__ import annotations

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .analysis import AnalysisError, analyze_session_record, collect_event_stats
from .replay import build_transcript, read_events
from .sessions import SessionError, SessionRecord, derived_status, format_command, format_duration, iter_sessions, resolve_session


def serialize_session_summary(record: SessionRecord) -> dict[str, Any]:
    """Build session list data for the dashboard."""

    meta = record.meta
    stats = collect_event_stats(record)
    return {
        "id": meta.id,
        "short_id": meta.id[:8],
        "name": meta.name,
        "status": derived_status(meta),
        "cwd": meta.cwd,
        "command": format_command(meta.command),
        "started_at": meta.started_at,
        "ended_at": meta.ended_at,
        "last_activity_at": meta.last_activity_at,
        "duration": format_duration(meta.started_at, meta.ended_at),
        "exit_code": meta.exit_code,
        "rows": meta.rows,
        "cols": meta.cols,
        "stats": stats.to_dict(),
    }


def serialize_session_detail(record: SessionRecord) -> dict[str, Any]:
    """Build detailed session data for the dashboard."""

    events = read_events(record.events_path, tolerate_partial=True)
    transcript = build_transcript(events)
    summary = serialize_session_summary(record)
    return {
        "session": summary,
        "transcript": [turn.to_dict() for turn in transcript],
        "meta": record.meta.to_dict(),
    }


def _json_bytes(payload: dict[str, Any] | list[dict[str, Any]]) -> bytes:
    return json.dumps(payload, indent=2).encode("utf-8")


def dashboard_html() -> str:
    """Return the single-page dashboard markup."""

    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>MindMirror Dashboard</title>
  <style>
    :root {
      --bg: #f4efe6;
      --panel: #fffaf1;
      --ink: #1f1a17;
      --muted: #75685d;
      --line: #d7cab8;
      --accent: #9f3d22;
      --accent-soft: #f2d7cb;
      --good: #216a4a;
      --warn: #8a5b00;
      --bad: #922b21;
      --shadow: 0 18px 40px rgba(79, 48, 27, 0.12);
      --mono: "JetBrains Mono", "SFMono-Regular", Consolas, monospace;
      --sans: "Iowan Old Style", "Palatino Linotype", "Book Antiqua", Georgia, serif;
    }

    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: var(--sans);
      color: var(--ink);
      background:
        radial-gradient(circle at top left, rgba(159, 61, 34, 0.12), transparent 28%),
        radial-gradient(circle at right 20%, rgba(33, 106, 74, 0.1), transparent 22%),
        linear-gradient(180deg, #faf4ea 0%, var(--bg) 100%);
      min-height: 100vh;
    }

    .shell {
      max-width: 1400px;
      margin: 0 auto;
      padding: 28px 20px 40px;
    }

    .hero {
      display: grid;
      gap: 10px;
      margin-bottom: 22px;
    }

    .eyebrow {
      font-family: var(--mono);
      text-transform: uppercase;
      letter-spacing: 0.12em;
      font-size: 12px;
      color: var(--accent);
    }

    h1 {
      margin: 0;
      font-size: clamp(34px, 6vw, 64px);
      line-height: 0.95;
      letter-spacing: -0.04em;
    }

    .subtitle {
      max-width: 700px;
      color: var(--muted);
      font-size: 18px;
      line-height: 1.45;
    }

    .summary-grid {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 14px;
      margin-bottom: 22px;
    }

    .card, .session-list, .detail-panel {
      background: color-mix(in srgb, var(--panel) 90%, white 10%);
      border: 1px solid var(--line);
      border-radius: 20px;
      box-shadow: var(--shadow);
    }

    .card {
      padding: 18px;
    }

    .card-label {
      color: var(--muted);
      font-size: 13px;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      margin-bottom: 8px;
    }

    .card-value {
      font-size: clamp(28px, 3vw, 42px);
      line-height: 1;
    }

    .layout {
      display: grid;
      grid-template-columns: 380px minmax(0, 1fr);
      gap: 18px;
      align-items: start;
    }

    .session-list {
      overflow: hidden;
    }

    .panel-header {
      padding: 16px 18px;
      border-bottom: 1px solid var(--line);
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
    }

    .panel-title {
      font-size: 18px;
      margin: 0;
    }

    .session-items {
      display: grid;
      gap: 1px;
      background: var(--line);
    }

    .session-item {
      border: 0;
      width: 100%;
      text-align: left;
      padding: 16px 18px;
      background: var(--panel);
      cursor: pointer;
      transition: background 140ms ease, transform 140ms ease;
      font: inherit;
      color: inherit;
    }

    .session-item:hover,
    .session-item.active {
      background: linear-gradient(90deg, rgba(159, 61, 34, 0.12), rgba(159, 61, 34, 0.04));
    }

    .session-item.active {
      box-shadow: inset 4px 0 0 var(--accent);
    }

    .session-name-row,
    .session-meta-row,
    .detail-kv {
      display: flex;
      justify-content: space-between;
      gap: 12px;
      align-items: baseline;
    }

    .session-name {
      font-size: 18px;
    }

    .mono {
      font-family: var(--mono);
      font-size: 12px;
    }

    .muted {
      color: var(--muted);
    }

    .status {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 4px 10px;
      border-radius: 999px;
      font-family: var(--mono);
      font-size: 12px;
      background: var(--accent-soft);
    }

    .status.good { background: rgba(33, 106, 74, 0.14); color: var(--good); }
    .status.warn { background: rgba(138, 91, 0, 0.15); color: var(--warn); }
    .status.bad { background: rgba(146, 43, 33, 0.14); color: var(--bad); }

    .detail-panel {
      padding-bottom: 8px;
      min-height: 720px;
    }

    .detail-body {
      padding: 18px;
      display: grid;
      gap: 18px;
    }

    .detail-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 12px 18px;
    }

    .detail-block {
      background: rgba(255, 255, 255, 0.5);
      border: 1px solid var(--line);
      border-radius: 16px;
      padding: 14px 16px;
    }

    .detail-block h3 {
      margin: 0 0 10px;
      font-size: 15px;
    }

    .turns {
      display: grid;
      gap: 12px;
    }

    .turn {
      border: 1px solid var(--line);
      border-radius: 16px;
      padding: 14px 16px;
      background: rgba(255, 255, 255, 0.6);
    }

    .turn.assistant {
      border-left: 5px solid #c9683b;
    }

    .turn.user {
      border-left: 5px solid #2d7b57;
    }

    .turn-header {
      display: flex;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 8px;
      font-family: var(--mono);
      font-size: 12px;
      color: var(--muted);
    }

    .turn-content {
      margin: 0;
      white-space: pre-wrap;
      word-break: break-word;
      font-family: var(--mono);
      font-size: 13px;
      line-height: 1.5;
    }

    .action-row {
      display: flex;
      gap: 10px;
      flex-wrap: wrap;
      align-items: center;
    }

    .action-button {
      border: 0;
      border-radius: 999px;
      padding: 10px 16px;
      background: var(--accent);
      color: #fff8f2;
      font-family: var(--mono);
      font-size: 12px;
      cursor: pointer;
    }

    .action-button[disabled] {
      opacity: 0.55;
      cursor: wait;
    }

    .action-input {
      min-width: 220px;
      border: 1px solid var(--line);
      border-radius: 12px;
      padding: 10px 12px;
      background: rgba(255, 255, 255, 0.9);
      color: var(--ink);
      font-family: var(--mono);
      font-size: 12px;
    }

    .analysis-list {
      display: grid;
      gap: 12px;
    }

    .empty-state {
      padding: 42px 18px;
      text-align: center;
      color: var(--muted);
    }

    @media (max-width: 1100px) {
      .layout { grid-template-columns: 1fr; }
      .summary-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }

    @media (max-width: 700px) {
      .shell { padding: 18px 14px 28px; }
      .summary-grid, .detail-grid { grid-template-columns: 1fr; }
      .session-name-row, .session-meta-row, .detail-kv, .turn-header, .panel-header { flex-direction: column; align-items: flex-start; }
    }
  </style>
</head>
<body>
  <main class="shell">
    <section class="hero">
      <div class="eyebrow">MindMirror / Local Dashboard</div>
      <h1>See how you use AI.</h1>
      <div class="subtitle">A local view of recorded sessions, event volume, and inferred user-assistant turns. This is a recorder-side dashboard, so transcript turns are heuristic rather than ground truth.</div>
    </section>

    <section class="summary-grid">
      <article class="card">
        <div class="card-label">Sessions</div>
        <div class="card-value" id="summary-sessions">0</div>
      </article>
      <article class="card">
        <div class="card-label">Input Events</div>
        <div class="card-value" id="summary-input-events">0</div>
      </article>
      <article class="card">
        <div class="card-label">Output Events</div>
        <div class="card-value" id="summary-output-events">0</div>
      </article>
      <article class="card">
        <div class="card-label">Output Bytes</div>
        <div class="card-value" id="summary-output-bytes">0</div>
      </article>
    </section>

    <section class="layout">
      <aside class="session-list">
        <div class="panel-header">
          <h2 class="panel-title">Sessions</h2>
          <div class="mono muted" id="session-count-label">0 loaded</div>
        </div>
        <div class="session-items" id="session-items"></div>
      </aside>

      <section class="detail-panel">
        <div class="panel-header">
          <h2 class="panel-title" id="detail-title">Select a session</h2>
          <div class="mono muted" id="detail-subtitle">No session selected</div>
        </div>
        <div class="detail-body" id="detail-body">
          <div class="empty-state">Pick a session on the left to inspect metadata, event volume, and inferred transcript turns.</div>
        </div>
      </section>
    </section>
  </main>

  <script>
    const state = {
      sessions: [],
      selectedId: null,
      analysisBySession: {},
      apiKey: localStorage.getItem("mindmirror.openaiApiKey") || "",
      model: localStorage.getItem("mindmirror.openaiModel") || "gpt-4o-mini",
    };

    function formatNumber(value) {
      return new Intl.NumberFormat().format(value || 0);
    }

    function statusClass(status) {
      if (status === "finished") return "good";
      if (status === "starting" || status === "active" || status === "stale") return "warn";
      return "bad";
    }

    function summarizeSessions(sessions) {
      const totals = { sessions: sessions.length, inputEvents: 0, outputEvents: 0, outputBytes: 0 };
      for (const session of sessions) {
        totals.inputEvents += session.stats.input_events;
        totals.outputEvents += session.stats.output_events;
        totals.outputBytes += session.stats.output_bytes;
      }
      document.getElementById("summary-sessions").textContent = formatNumber(totals.sessions);
      document.getElementById("summary-input-events").textContent = formatNumber(totals.inputEvents);
      document.getElementById("summary-output-events").textContent = formatNumber(totals.outputEvents);
      document.getElementById("summary-output-bytes").textContent = formatNumber(totals.outputBytes);
      document.getElementById("session-count-label").textContent = `${totals.sessions} loaded`;
    }

    function renderSessionList() {
      const root = document.getElementById("session-items");
      if (!state.sessions.length) {
        root.innerHTML = `<div class="empty-state">No recorded sessions found.</div>`;
        return;
      }
      root.innerHTML = state.sessions.map((session) => `
        <button class="session-item ${session.id === state.selectedId ? "active" : ""}" data-id="${session.id}">
          <div class="session-name-row">
            <div class="session-name">${escapeHtml(session.name)}</div>
            <div class="status ${statusClass(session.status)}">${escapeHtml(session.status)}</div>
          </div>
          <div class="session-meta-row">
            <div class="mono muted">${escapeHtml(session.short_id)}</div>
            <div class="mono muted">${escapeHtml(session.duration)}</div>
          </div>
          <div class="mono muted" style="margin-top:8px">${escapeHtml(session.command || "(default shell)")}</div>
        </button>
      `).join("");
      for (const node of root.querySelectorAll(".session-item")) {
        node.addEventListener("click", () => loadDetail(node.dataset.id));
      }
    }

    function escapeHtml(value) {
      return String(value ?? "")
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;");
    }

    async function loadSessions() {
      const response = await fetch("/api/sessions");
      const sessions = await response.json();
      state.sessions = sessions;
      if (!state.selectedId && sessions.length) {
        state.selectedId = sessions[0].id;
      }
      summarizeSessions(sessions);
      renderSessionList();
      if (state.selectedId) {
        await loadDetail(state.selectedId, false);
      }
    }

    function detailItem(label, value) {
      return `<div class="detail-kv"><span class="muted">${escapeHtml(label)}</span><span class="mono">${escapeHtml(value)}</span></div>`;
    }

    function renderAnalysis(analysis) {
      if (!analysis) {
        return `
          <div class="empty-state" style="padding:18px 0 0;text-align:left">
            Run AI analysis to get prompt-improvement suggestions and suspicious terminal activity findings.
          </div>
        `;
      }
      return `
        <div class="analysis-list">
          <section>
            <div class="muted" style="margin-bottom:8px">Summary</div>
            <div>${escapeHtml(analysis.overall_summary)}</div>
          </section>
          <section>
            <div class="muted" style="margin-bottom:8px">User’s Intended Outcome</div>
            <div>${escapeHtml(analysis.intended_outcome)}</div>
          </section>
          <section>
            <div class="muted" style="margin-bottom:8px">How The User Asked</div>
            <div>${escapeHtml(analysis.how_user_asked)}</div>
          </section>
          <section>
            <div class="muted" style="margin-bottom:8px">How The AI Interpreted It</div>
            <div>${escapeHtml(analysis.ai_interpretation)}</div>
          </section>
          <section>
            <div class="muted" style="margin-bottom:8px">Interaction Patterns</div>
            ${analysis.interaction_patterns.length ? analysis.interaction_patterns.map((item) => `<div class="mono" style="margin-bottom:6px">- ${escapeHtml(item)}</div>`).join("") : '<div class="muted">None noted.</div>'}
          </section>
          <section>
            <div class="muted" style="margin-bottom:8px">Prompt Improvements</div>
            ${analysis.prompt_improvements.length ? analysis.prompt_improvements.map((item, index) => `
              <article class="turn assistant">
                <div class="turn-header"><span>${index + 1}. ${escapeHtml(item.issue)}</span></div>
                <pre class="turn-content">Evidence: ${escapeHtml(item.evidence)}\n\nBetter prompt:\n${escapeHtml(item.better_prompt)}</pre>
              </article>
            `).join("") : '<div class="muted">None returned.</div>'}
          </section>
          <section>
            <div class="muted" style="margin-bottom:8px">Where The Conversation Needed Repair</div>
            ${analysis.conversation_repair_points.length ? analysis.conversation_repair_points.map((item, index) => `
              <article class="turn user">
                <div class="turn-header"><span>${index + 1}. ${escapeHtml(item.issue)}</span></div>
                <pre class="turn-content">Evidence: ${escapeHtml(item.evidence)}\n\nSuggested repair:\n${escapeHtml(item.suggested_repair)}</pre>
              </article>
            `).join("") : '<div class="muted">No repair point stood out.</div>'}
          </section>
          <section>
            <div class="muted" style="margin-bottom:8px">Apparent Resolution</div>
            <article class="turn assistant">
              <div class="turn-header"><span>${escapeHtml(analysis.apparent_resolution.status)}</span></div>
              <pre class="turn-content">Evidence: ${escapeHtml(analysis.apparent_resolution.evidence)}\n\nNext step:\n${escapeHtml(analysis.apparent_resolution.next_step)}</pre>
            </article>
          </section>
          <section>
            <div class="muted" style="margin-bottom:8px">Suspicious Activity</div>
            ${analysis.suspicious_activity.length ? analysis.suspicious_activity.map((item, index) => `
              <article class="turn user">
                <div class="turn-header"><span>${index + 1}. ${escapeHtml(item.label)}</span><span>${escapeHtml(item.severity)}</span></div>
                <pre class="turn-content">Evidence: ${escapeHtml(item.evidence)}\n\nWhy it matters:\n${escapeHtml(item.explanation)}</pre>
              </article>
            `).join("") : '<div class="muted">Nothing concrete stood out.</div>'}
          </section>
        </div>
      `;
    }

    async function runAnalysis(id) {
      const detailBody = document.getElementById("detail-body");
      const button = document.getElementById("analyze-button");
      const status = document.getElementById("analyze-status");
      const apiKeyInput = document.getElementById("openai-api-key");
      const modelInput = document.getElementById("openai-model");
      state.apiKey = apiKeyInput ? apiKeyInput.value.trim() : state.apiKey;
      state.model = modelInput ? modelInput.value.trim() : state.model;
      localStorage.setItem("mindmirror.openaiApiKey", state.apiKey);
      localStorage.setItem("mindmirror.openaiModel", state.model);
      if (button) {
        button.disabled = true;
      }
      if (status) {
        status.textContent = "Running AI analysis...";
      }
      try {
        const response = await fetch(`/api/sessions/${encodeURIComponent(id)}/analyze`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            api_key: state.apiKey || null,
            model: state.model || null,
          }),
        });
        const payload = await response.json();
        if (!response.ok) {
          throw new Error(payload.error || "Analysis failed");
        }
        state.analysisBySession[id] = payload;
        await loadDetail(id, false);
      } catch (error) {
        console.error(error);
        if (status) {
          status.textContent = error.message;
        } else {
          detailBody.innerHTML = `<div class="empty-state">${escapeHtml(error.message || "Analysis failed.")}</div>`;
        }
      } finally {
        if (button) {
          button.disabled = false;
        }
      }
    }

    async function loadDetail(id, rerenderList = true) {
      state.selectedId = id;
      if (rerenderList) {
        renderSessionList();
      }
      const response = await fetch(`/api/sessions/${encodeURIComponent(id)}`);
      if (!response.ok) {
        document.getElementById("detail-body").innerHTML = `<div class="empty-state">Failed to load session details.</div>`;
        return;
      }
      const payload = await response.json();
      const session = payload.session;
      const transcript = payload.transcript;
      const analysis = state.analysisBySession[id] || null;
      document.getElementById("detail-title").textContent = session.name;
      document.getElementById("detail-subtitle").textContent = `${session.short_id} · ${session.command || "(default shell)"} · ${session.status}`;
      document.getElementById("detail-body").innerHTML = `
        <div class="detail-block">
          <div class="action-row">
            <input class="action-input" id="openai-api-key" type="password" placeholder="Paste OpenAI API key" value="${escapeHtml(state.apiKey)}">
            <input class="action-input" id="openai-model" type="text" placeholder="Model" value="${escapeHtml(state.model)}">
            <button class="action-button" id="analyze-button">Analyze With AI</button>
            <div class="mono muted" id="analyze-status">${analysis ? `Last result from ${escapeHtml(analysis.model)}` : 'Default model: gpt-4o-mini. API key can be pasted here or supplied via OPENAI_API_KEY.'}</div>
          </div>
        </div>
        <div class="detail-grid">
          <section class="detail-block">
            <h3>Session</h3>
            ${detailItem("Started", session.started_at)}
            ${detailItem("Ended", session.ended_at || "-")}
            ${detailItem("Duration", session.duration)}
            ${detailItem("Exit Code", session.exit_code ?? "-")}
            ${detailItem("CWD", session.cwd)}
          </section>
          <section class="detail-block">
            <h3>Terminal</h3>
            ${detailItem("Rows", session.rows)}
            ${detailItem("Cols", session.cols)}
            ${detailItem("Input Events", session.stats.input_events)}
            ${detailItem("Output Events", session.stats.output_events)}
            ${detailItem("Output Bytes", session.stats.output_bytes)}
          </section>
        </div>
        <section class="detail-block">
          <h3>Other Events</h3>
          ${Object.entries(session.stats.other_event_counts).map(([key, value]) => detailItem(key, value)).join("") || '<div class="muted">No non-IO events recorded.</div>'}
        </section>
        <section class="detail-block">
          <h3>Transcript</h3>
          <div class="turns">
            ${transcript.length ? transcript.map((turn, index) => `
              <article class="turn ${escapeHtml(turn.role)}">
                <div class="turn-header">
                  <span>${index + 1}. ${escapeHtml(turn.role)}</span>
                  <span>confidence ${Number(turn.confidence).toFixed(2)} · events ${escapeHtml(turn.raw_event_count)}</span>
                </div>
                <pre class="turn-content">${escapeHtml(turn.content)}</pre>
              </article>
            `).join("") : '<div class="muted">No transcript turns inferred for this session.</div>'}
          </div>
        </section>
        <section class="detail-block">
          <h3>AI Analysis</h3>
          ${renderAnalysis(analysis)}
        </section>
      `;
      document.getElementById("analyze-button").addEventListener("click", () => runAnalysis(id));
    }

    loadSessions().catch((error) => {
      console.error(error);
      document.getElementById("detail-body").innerHTML = `<div class="empty-state">Failed to load dashboard data.</div>`;
    });
  </script>
</body>
</html>
"""


def create_dashboard_handler(root: Path | None = None) -> type[BaseHTTPRequestHandler]:
    """Create a request handler bound to a session root."""

    class DashboardHandler(BaseHTTPRequestHandler):
        """Serve dashboard HTML and session JSON."""

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/":
                self._send_html(dashboard_html())
                return
            if parsed.path == "/api/sessions":
                self._send_json([serialize_session_summary(record) for record in iter_sessions(root)])
                return
            if parsed.path.startswith("/api/sessions/"):
                if parsed.path.endswith("/analyze"):
                    self._send_json({"error": "Use POST for analysis"}, status=HTTPStatus.METHOD_NOT_ALLOWED)
                    return
                identifier = unquote(parsed.path.rsplit("/", 1)[-1])
                try:
                    resolved = resolve_session(identifier, root)
                except SessionError as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
                    return
                self._send_json(serialize_session_detail(resolved.record))
                return
            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if not parsed.path.startswith("/api/sessions/") or not parsed.path.endswith("/analyze"):
                self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
                return
            payload: dict[str, Any] = {}
            try:
                raw_length = self.headers.get("Content-Length", "0")
                length = int(raw_length)
            except ValueError:
                self._send_json({"error": "Invalid Content-Length"}, status=HTTPStatus.BAD_REQUEST)
                return
            if length > 0:
                try:
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                except json.JSONDecodeError:
                    self._send_json({"error": "Invalid JSON body"}, status=HTTPStatus.BAD_REQUEST)
                    return
                if not isinstance(payload, dict):
                    self._send_json({"error": "Expected JSON object body"}, status=HTTPStatus.BAD_REQUEST)
                    return
            identifier = unquote(parsed.path.split("/")[-2])
            try:
                resolved = resolve_session(identifier, root)
                result = analyze_session_record(
                    resolved.record,
                    model=payload.get("model") or None,
                    api_key=payload.get("api_key") or None,
                )
            except SessionError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
                return
            except AnalysisError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_GATEWAY)
                return
            self._send_json(result.to_dict())

        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_html(self, text: str) -> None:
            body = text.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, payload: Any, *, status: HTTPStatus = HTTPStatus.OK) -> None:
            body = _json_bytes(payload)
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return DashboardHandler


def serve_dashboard(*, host: str, port: int, root: Path | None = None) -> int:
    """Start the local dashboard server."""

    server = ThreadingHTTPServer((host, port), create_dashboard_handler(root))
    bound_host, bound_port = server.server_address[:2]
    print(f"MindMirror dashboard: http://{bound_host}:{bound_port}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
