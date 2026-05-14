#!/usr/bin/env python3
"""
Cowork Coach MCP server.

Exposes the analyzer logic as MCP tools so a Cowork chat agent can:
- refresh_dashboard()       — re-scan sessions and return a self-contained HTML dashboard
- list_my_sessions()        — list recent sessions with stats
- get_session_details(id)   — read a specific session and summarise it
- audit_scheduled_task(name) — open a scheduled task's SKILL.md so the chat agent can critique it

Runs as a native Python process launched by Cowork via .mcp.json. Has full
filesystem access — no sandbox.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Make sibling module importable when launched via `python server.py` or `python -m server`
sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcp.server.fastmcp import FastMCP

import analyzer
import classification

mcp = FastMCP("nimbus")


def _load_sessions():
    """Walk the sessions folder and return (root, [SessionRecord]). Raises on error."""
    root = analyzer.default_sessions_dir()
    if root is None or not root.exists():
        raise FileNotFoundError(
            "Cowork sessions folder not found. Checked common locations for this platform."
        )
    dirs = list(analyzer.find_session_dirs(root))
    sessions = []
    for sd in dirs:
        try:
            sessions.append(analyzer.analyse_session(sd))
        except Exception:
            continue
    return root, sessions


def _rules_path() -> Path:
    return Path(__file__).resolve().parent / "workstreams.yaml"


@mcp.tool()
def refresh_dashboard() -> str:
    """Re-scan the local Cowork sessions folder, compute analytics, and return a complete self-contained HTML dashboard ready to feed into a Cowork artifact. Use this when the user types /coach, says "show me my Cowork usage", "refresh my dashboard", or any equivalent. The returned string is HTML (starts with <!doctype html>) and should be passed to mcp__cowork__create_artifact or update_artifact via a file write."""
    try:
        root, sessions = _load_sessions()
    except FileNotFoundError as e:
        return f"ERROR: {e}"

    if not sessions:
        return f"ERROR: No sessions parsed at {root}. The folder is empty or unreadable."

    rules = analyzer.load_workstreams(_rules_path())
    display_name = analyzer.load_display_name(_rules_path())
    agg = analyzer.aggregate(sessions)
    dupes = analyzer.cluster_duplicates(sessions)
    streams = analyzer.build_workstreams(sessions, rules)
    cleanups = analyzer.find_cleanups(sessions)
    html = analyzer.build_html(sessions, agg, dupes, streams, cleanups, display_name=display_name)
    return html


@mcp.tool()
def list_my_sessions(limit: int = 30) -> str:
    """List the user's most recent local Cowork sessions with key stats (title, ID, messages, tool calls, outputs, estimated tokens). Useful when the user wants a quick scan of recent activity or asks "what sessions have I been running".  Default limit is 30."""
    try:
        root, sessions = _load_sessions()
    except FileNotFoundError as e:
        return f"ERROR: {e}"

    sessions.sort(key=lambda s: s.get("modified") or 0, reverse=True)
    sessions = sessions[: max(1, limit)]
    lines = [f"{len(sessions)} most recent sessions out of {len(list(analyzer.find_session_dirs(root)))}:", ""]
    for s in sessions:
        title = (s.get("title") or s["id"])[:80]
        lines.append(f"- {title}")
        lines.append(
            f"    id: {s['id']}  msgs: {s['message_count']}  "
            f"tools: {s['tool_call_count']}  outputs: {s['outputs_count']}  "
            f"tokens~: {s['estimated_tokens']:,}  errors: {s['error_count']}"
        )
    return "\n".join(lines)


@mcp.tool()
def get_session_details(session_id: str) -> str:
    """Read a specific session's transcript and return a structured summary: title, counts, top tools, MCPs used, skills invoked. Use when the user asks "what was in session local_xxx", clicks a session detail button, or sends "Coach action: show details for session <id>"."""
    try:
        root, _ = _load_sessions()
    except FileNotFoundError as e:
        return f"ERROR: {e}"

    matches = [p for p in root.rglob(session_id) if p.is_dir() and p.name == session_id]
    if not matches:
        return f"ERROR: No session directory found named {session_id} under {root}."

    rec = analyzer.analyse_session(matches[0])
    lines = [
        f"Session: {rec.get('title') or rec['id']}",
        f"ID: {rec['id']}",
        f"Path: {matches[0]}",
        f"Messages: {rec['message_count']} (user: {rec['user_message_count']}, assistant: {rec['assistant_message_count']})",
        f"Tool calls: {rec['tool_call_count']}",
        f"Output files: {rec['outputs_count']}",
        f"Estimated tokens: ~{rec['estimated_tokens']:,}",
        f"Errors: {rec['error_count']}",
        f"Status: {rec.get('status', 'unknown')}",
    ]
    if rec.get("tool_breakdown"):
        top = rec["tool_breakdown"].most_common(5)
        lines.append("")
        lines.append("Top tools: " + ", ".join(f"{n} ({c})" for n, c in top))
    if rec.get("mcp_calls"):
        top = rec["mcp_calls"].most_common(5)
        lines.append("Top MCPs: " + ", ".join(f"{n} ({c})" for n, c in top))
    if rec.get("skill_invocations"):
        top = rec["skill_invocations"].most_common(5)
        lines.append("Skills used: " + ", ".join(f"{n} ({c})" for n, c in top))
    return "\n".join(lines)


@mcp.tool()
def audit_scheduled_task(task_name: str) -> str:
    """Locate a scheduled task's SKILL.md on disk and return its full prompt text plus folder path. Use when the user asks to audit a scheduled task or when "Coach action: audit prompt for scheduled task <name>" arrives. The chat agent then critiques the returned prompt and proposes edits."""
    home = Path.home()
    base = home / "Documents" / "Claude" / "Scheduled"
    if not base.exists():
        return f"ERROR: Scheduled tasks folder not found at {base}."

    candidate = base / task_name
    if not candidate.exists():
        matches = [p for p in base.iterdir() if p.is_dir() and task_name.lower() in p.name.lower()]
        if not matches:
            return f"ERROR: No scheduled task folder matches '{task_name}' under {base}."
        if len(matches) > 1:
            names = ", ".join(p.name for p in matches)
            return f"AMBIGUOUS: Multiple matches for '{task_name}': {names}. Pass the exact name."
        candidate = matches[0]

    skill_md = candidate / "SKILL.md"
    if not skill_md.exists():
        return f"ERROR: SKILL.md not found at {skill_md}."

    prompt = skill_md.read_text(encoding="utf-8", errors="replace")
    return f"=== Scheduled task: {candidate.name} ===\nPath: {skill_md}\n\n--- Prompt body ---\n{prompt}"



@mcp.tool()
def save_share_card_png(name_label: str = "", output_path: str = "") -> str:
    """Render the user's current Nimbus class card as a 1080x1350 PNG and save to disk.
    Uses resvg-py (pure-Python, cross-platform, ships pre-built wheels for Windows/macOS/Linux on PyPI).

    Use when the user clicks the Download PNG button in the share modal, or asks
    'save my Nimbus card as PNG', or sends a 'Coach action: save card as PNG' prompt.

    name_label: the name to print on the card. If empty, Nimbus auto-detects from the OS account
        (e.g. 'Adwait' from a Windows user named 'Adwait Nautiyal') and falls back to 'Adventurer'.
    output_path: optional absolute path. If empty, saves to the user's Documents or home folder as nimbus-card.png."""
    try:
        import resvg_py
    except ImportError:
        return ("ERROR: resvg-py is not installed. Install it with: pip install resvg-py\n"
                "It ships pre-built wheels for Windows, macOS, and Linux — no system dependencies needed.")

    try:
        root, sessions = _load_sessions()
    except FileNotFoundError as e:
        return f"ERROR: {e}"
    if not sessions:
        return f"ERROR: No sessions found at {root}."

    rules = analyzer.load_workstreams(_rules_path())
    agg = analyzer.aggregate(sessions)
    streams = analyzer.build_workstreams(sessions, rules)

    profile = {
        "total_sessions": agg["session_count"],
        "total_tokens": agg["total_tokens_est"],
        "total_outputs": agg["total_outputs"],
        "total_subagents": agg["total_subagents"],
        "scheduled_session_count": sum(1 for s in sessions if (s.get("title") or "").startswith("Scheduled:")),
        "tool_breakdown": agg["tool_breakdown"],
        "mcp_breakdown": agg["mcp_breakdown"],
        "skill_breakdown": agg["skill_breakdown"],
        "output_type_breakdown": agg["output_type_breakdown"],
        "session_titles": [s.get("title") or s["id"] for s in sessions],
    }
    classy = classification.classify(profile)
    effective_name = name_label or analyzer.load_display_name(_rules_path())
    svg = classification.render_share_card_svg(classy, name_label=effective_name)

    if not output_path:
        candidates = [
            Path.home() / "Documents" / "nimbus-card.png",
            Path.home() / "Desktop" / "nimbus-card.png",
            Path.home() / "nimbus-card.png",
        ]
        for c in candidates:
            try:
                c.parent.mkdir(parents=True, exist_ok=True)
                output_path = str(c)
                break
            except OSError:
                continue

    try:
        png_bytes = resvg_py.svg_to_bytes(svg_string=svg)
        with open(output_path, "wb") as f:
            f.write(bytes(png_bytes))
        return (f"PNG saved to: {output_path}\n"
                f"Class: {classy['class_name']} ({classy['primary']} x {classy['secondary']})\n"
                f"Level: {classy['level']}\n"
                f"Card is 1080x1350 (Instagram/LinkedIn 4:5 portrait). Ready to upload directly.")
    except Exception as e:
        return f"ERROR rendering or saving PNG: {type(e).__name__}: {e}"


if __name__ == "__main__":
    mcp.run()
