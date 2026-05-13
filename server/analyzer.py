#!/usr/bin/env python3
"""
Cowork Coach analyzer — read local Cowork sessions, compute analytics, write HTML.

Outputs a self-contained HTML dashboard. The skill that wraps this script feeds
the HTML into a Cowork artifact so the user sees it in their sidebar.

Action buttons in the rendered HTML use window.sendPrompt() to fire structured
prompts back to the chat agent, which handles them via the scheduled-tasks MCP.

Usage:
    python analyze.py
    python analyze.py --sessions-dir "C:\\path\\to\\sessions"
    python analyze.py --output /tmp/coach.html
    python analyze.py --since 14   # last 14 days only
    python analyze.py --verbose
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

import classification


# ---------------------------------------------------------------------------
# Cross-platform path discovery
# ---------------------------------------------------------------------------

def candidate_sessions_dirs():
    """Yield likely locations of the Cowork sessions root, ordered by likelihood."""
    home = Path.home()
    if sys.platform == "win32":
        # Microsoft Store install of Claude Desktop (sandboxed).
        store_root = home / "AppData" / "Local" / "Packages"
        if store_root.exists():
            for pkg in store_root.glob("Claude_*"):
                p = pkg / "LocalCache" / "Roaming" / "Claude" / "local-agent-mode-sessions"
                if p.exists():
                    yield p
        # Regular install.
        appdata = os.environ.get("APPDATA")
        if appdata:
            p = Path(appdata) / "Claude" / "local-agent-mode-sessions"
            if p.exists():
                yield p
        # Local app data fallback.
        localappdata = os.environ.get("LOCALAPPDATA")
        if localappdata:
            p = Path(localappdata) / "Claude" / "local-agent-mode-sessions"
            if p.exists():
                yield p
    elif sys.platform == "darwin":
        p = home / "Library" / "Application Support" / "Claude" / "local-agent-mode-sessions"
        if p.exists():
            yield p
    else:
        p = home / ".config" / "Claude" / "local-agent-mode-sessions"
        if p.exists():
            yield p
        p = home / ".claude" / "sessions"
        if p.exists():
            yield p


def default_sessions_dir():
    for p in candidate_sessions_dirs():
        return p
    # Nothing exists — return the most likely place so the error message is informative.
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", "")) / "Claude" / "local-agent-mode-sessions"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / "local-agent-mode-sessions"
    return Path.home() / ".config" / "Claude" / "local-agent-mode-sessions"


SESSION_DIR_PAT = re.compile(r"^local_[0-9a-f-]{20,}$", re.I)


def find_session_dirs(root: Path):
    if not root.exists():
        return
    for p in root.rglob("local_*"):
        if p.is_dir() and SESSION_DIR_PAT.match(p.name):
            yield p


# ---------------------------------------------------------------------------
# Workstream config (YAML, parsed without PyYAML)
# ---------------------------------------------------------------------------

def load_workstreams(yaml_path: Path):
    """Parse the simple workstreams.yaml schema without external dependencies."""
    streams = []
    current = None
    in_keywords = False
    if not yaml_path.exists():
        return streams
    for raw in yaml_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.rstrip("\n")
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped == "workstreams:":
            continue
        if stripped.startswith("- label:"):
            if current:
                streams.append(current)
            val = stripped[len("- label:"):].strip().strip('"').strip("'")
            current = {"label": val, "keywords": []}
            in_keywords = False
        elif stripped == "keywords:":
            in_keywords = True
        elif stripped.startswith("- ") and in_keywords and current is not None:
            val = stripped[2:].strip().strip('"').strip("'")
            current["keywords"].append(val.lower())
    if current:
        streams.append(current)
    return streams


def categorize(title: str, rules):
    t = (title or "").lower()
    for rule in rules:
        for kw in rule["keywords"]:
            if kw in t:
                return rule["label"]
    return "Ad-hoc / Other"


# ---------------------------------------------------------------------------
# Transcript parsing
# ---------------------------------------------------------------------------

def read_jsonl(path: Path):
    rows = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        pass
    return rows


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return None


MANIFEST_NAMES = ("manifest.json", "session.json", "metadata.json", "info.json")
TRANSCRIPT_GLOBS = ("transcript.jsonl", "messages.jsonl", "history.jsonl", "*.jsonl")


def find_manifest(session_dir: Path):
    for name in MANIFEST_NAMES:
        p = session_dir / name
        if p.exists():
            data = read_json(p)
            if data and isinstance(data, dict):
                return data
    return {}


def find_transcripts(session_dir: Path):
    seen, out = set(), []
    for pattern in TRANSCRIPT_GLOBS:
        for p in session_dir.glob(pattern):
            if p in seen:
                continue
            seen.add(p)
            out.append(p)
    for sub in ("logs", "transcripts", "history"):
        d = session_dir / sub
        if d.exists():
            for p in d.glob("*.jsonl"):
                if p in seen:
                    continue
                seen.add(p)
                out.append(p)
    return out


def extract_text(content):
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for block in content:
            if isinstance(block, dict):
                t = block.get("type")
                if t == "text":
                    out.append(block.get("text", ""))
                elif t == "tool_result":
                    c = block.get("content")
                    if isinstance(c, str):
                        out.append(c)
                    elif isinstance(c, list):
                        out.append(extract_text(c))
            elif isinstance(block, str):
                out.append(block)
        return "".join(out)
    if isinstance(content, dict):
        return content.get("text", "") or ""
    return str(content)


_SCHEDULED_TASK_RE = re.compile(r'^<scheduled-task\s+name="([^"]+)"', re.I)
_GARBAGE_PREFIXES = (
    "No tab group exists",
    "User has answered your questions",
    "STATUS.md",
    "Tool call failed",
    "Error:",
    "<command-message>",
    "<system-reminder>",
    "[Request interrupted",
)
_GARBAGE_CONTAINS = ("availableTabs", "contentSnippet", "tabId\":", "leafUuid")
_LINE_NUM = re.compile(r"^\d+\s*[\t]")
_YAML_DUMP = re.compile(r"^\d+\s+---")
_WORKFLOW_FILE = re.compile(r"^\s*#\s*(Workflow|Target|Config|TODO|Status)\b", re.I)


def prettify_title(s: str) -> str:
    if not s:
        return s
    m = _SCHEDULED_TASK_RE.match(s.strip())
    if m:
        return f"Scheduled: {m.group(1)}"
    if s.startswith("<sync_sources>"):
        return "Sync (workspace sources)"
    if s.startswith("<uploaded_files>"):
        return "Session started with file upload"
    return s


def is_meaningful_user_prose(s: str) -> bool:
    s = (s or "").strip()
    if len(s) < 4:
        return False
    if s[0] in "{[":
        return False
    if _LINE_NUM.match(s) or _YAML_DUMP.match(s):
        return False
    if _WORKFLOW_FILE.match(s):
        return False
    for p in _GARBAGE_PREFIXES:
        if s.startswith(p):
            return False
    head = s[:80]
    for tok in _GARBAGE_CONTAINS:
        if tok in head:
            return False
    return True


def to_ts(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(value.strip(), fmt).replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                continue
        try:
            return float(value)
        except ValueError:
            return None
    return None


def new_record(session_dir: Path):
    return {
        "id": session_dir.name,
        "title": None,
        "status": "unknown",
        "created": None,
        "modified": None,
        "is_child": False,
        "parent_id": None,
        "message_count": 0,
        "user_message_count": 0,
        "assistant_message_count": 0,
        "tool_call_count": 0,
        "tool_breakdown": Counter(),
        "mcp_calls": Counter(),
        "skill_invocations": Counter(),
        "subagent_spawns": 0,
        "subagent_types": Counter(),
        "file_ops": Counter(),
        "outputs_count": 0,
        "outputs_by_type": Counter(),
        "error_count": 0,
        "char_in": 0,
        "char_out": 0,
        "estimated_tokens": 0,
    }


def process_entry(entry: dict, rec: dict):
    if not isinstance(entry, dict):
        return

    if entry.get("type") == "summary" and entry.get("summary"):
        if not rec.get("title") or rec["title"] == rec["id"]:
            rec["title"] = entry["summary"]
        return

    inner = entry.get("message")
    if isinstance(inner, dict):
        role = inner.get("role") or entry.get("type") or ""
        content = inner.get("content")
        if content is None:
            content = inner.get("text", "")
    else:
        role = entry.get("role") or entry.get("type") or ""
        content = entry.get("content")
        if content is None:
            content = entry.get("text", "")

    text = extract_text(content)

    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "tool_use":
                name = block.get("name", "")
                rec["tool_call_count"] += 1
                rec["tool_breakdown"][name] += 1
                inp = block.get("input") or {}
                if name in ("Agent", "Task"):
                    rec["subagent_spawns"] += 1
                    rec["subagent_types"][inp.get("subagent_type", "general-purpose")] += 1
                elif name in ("Read", "Write", "Edit", "NotebookEdit"):
                    rec["file_ops"][name] += 1
                elif name == "Skill":
                    sk = inp.get("skill")
                    if sk:
                        rec["skill_invocations"][sk] += 1
                elif name.startswith("mcp__"):
                    parts = name.split("__")
                    server = parts[1] if len(parts) > 1 else name
                    rec["mcp_calls"][server] += 1
            elif btype == "tool_result":
                if block.get("is_error"):
                    rec["error_count"] += 1

    if role in ("user", "human"):
        rec["user_message_count"] += 1
        rec["char_in"] += len(text)
        if (not rec.get("title") or rec["title"] == rec["id"]) and text:
            cleaned = text.strip().split("\n")[0].strip()
            if cleaned.startswith("<scheduled-task") or cleaned.startswith("<sync_sources") or cleaned.startswith("<uploaded_files"):
                rec["title"] = prettify_title(cleaned)[:80]
            elif is_meaningful_user_prose(cleaned):
                rec["title"] = cleaned[:80]
    elif role == "assistant":
        rec["assistant_message_count"] += 1
        rec["char_out"] += len(text)
    rec["message_count"] += 1


def analyse_session(session_dir: Path):
    rec = new_record(session_dir)
    manifest = find_manifest(session_dir)
    rec["title"] = manifest.get("title") or manifest.get("name") or manifest.get("summary")
    rec["status"] = (manifest.get("status") or "unknown").lower()
    rec["parent_id"] = manifest.get("parent_session_id") or manifest.get("parent_id")
    rec["is_child"] = bool(rec["parent_id"]) or bool(manifest.get("is_child"))

    rec["created"] = to_ts(manifest.get("created_at") or manifest.get("created"))
    rec["modified"] = to_ts(manifest.get("updated_at") or manifest.get("modified"))
    try:
        st = session_dir.stat()
        if not rec["modified"]:
            rec["modified"] = st.st_mtime
        if not rec["created"]:
            rec["created"] = st.st_ctime
    except OSError:
        pass

    for tpath in find_transcripts(session_dir):
        for row in read_jsonl(tpath):
            process_entry(row, rec)

    outputs_dir = session_dir / "outputs"
    if outputs_dir.exists():
        for f in outputs_dir.rglob("*"):
            if f.is_file():
                rec["outputs_count"] += 1
                ext = f.suffix.lower().lstrip(".") or "noext"
                rec["outputs_by_type"][ext] += 1

    rec["estimated_tokens"] = (rec["char_in"] + rec["char_out"]) // 4
    if not rec["title"]:
        rec["title"] = rec["id"]
    return rec


# ---------------------------------------------------------------------------
# MCP friendly names (extend as needed)
# ---------------------------------------------------------------------------

MCP_FRIENDLY = {
    "Claude_in_Chrome": "Claude in Chrome",
    "1d21d62e-ba5c-4c74-a09a-7196ab6cddf1": "Google Calendar",
    "58277b17-dd87-493b-b093-f7441fc8ee51": "Connectors registry",
    "72e34c78-5c44-4629-82b6-cb0c61081c47": "Google Drive",
    "c01ce7a9-5f72-499c-b094-117bedd62839": "Canva",
}


def friendly_mcp(name): return MCP_FRIENDLY.get(name, name)


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

STOP = set("a an the of to for in on and or my your with from about at is are be this that i it vs via".split())


def tokens(s):
    return set(w for w in re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower()).split() if len(w) > 2 and w not in STOP)


def jaccard(a, b):
    if not a or not b:
        return 0.0
    i = len(a & b)
    u = len(a | b)
    return i / u if u else 0.0


def cluster_duplicates(sessions, threshold=0.5, min_size=3, max_groups=6):
    items = [(s, tokens(s.get("title") or "")) for s in sessions]
    used, groups = set(), []
    for i, (si, ti) in enumerate(items):
        if i in used or not ti:
            continue
        members = [si]
        used.add(i)
        for j in range(i + 1, len(items)):
            if j in used:
                continue
            sj, tj = items[j]
            if jaccard(ti, tj) >= threshold:
                members.append(sj)
                used.add(j)
        if len(members) >= min_size:
            groups.append({"theme": si.get("title") or si["id"], "members": members})
    groups.sort(key=lambda g: len(g["members"]), reverse=True)
    return groups[:max_groups]


def build_workstreams(sessions, rules):
    streams = defaultdict(lambda: {"sessions": 0, "messages": 0, "tokens": 0, "tool_calls": 0, "outputs": 0, "errors": 0, "members": []})
    for s in sessions:
        label = categorize(s.get("title") or "", rules)
        st = streams[label]
        st["sessions"] += 1
        st["messages"] += s["message_count"]
        st["tokens"] += s["estimated_tokens"]
        st["tool_calls"] += s["tool_call_count"]
        st["outputs"] += s["outputs_count"]
        st["errors"] += s["error_count"]
        st["members"].append(s)
    return dict(streams)


def find_cleanups(sessions):
    cleanups = []

    sched = defaultdict(lambda: {"count": 0, "tokens": 0, "err_runs": 0, "total_errors": 0, "members": []})
    for s in sessions:
        title = s.get("title") or ""
        if title.startswith("Scheduled: "):
            name = title.replace("Scheduled: ", "", 1)
            b = sched[name]
            b["count"] += 1
            b["tokens"] += s["estimated_tokens"]
            b["total_errors"] += s["error_count"]
            if s["error_count"] > 0:
                b["err_runs"] += 1
            b["members"].append(s)

    top_sched = sorted(sched.items(), key=lambda kv: kv[1]["tokens"], reverse=True)[:5]
    for name, st in top_sched:
        if st["tokens"] < 50_000:
            continue
        err_pct = int(100 * st["err_runs"] / max(1, st["count"]))
        avg_tok = st["tokens"] // max(1, st["count"])
        if err_pct >= 50:
            action = f"hits at least one error in {err_pct}% of runs"
            level = "alert"
        elif err_pct >= 20:
            action = f"some runs error ({err_pct}%)"
            level = "warn"
        else:
            action = "review whether it still needs to run this often"
            level = "warn"
        cleanups.append({
            "kind": "scheduled_task",
            "name": name,
            "level": level,
            "title": f"Scheduled: {name}",
            "detail": f"{st['count']} runs · ~{fmt_short(st['tokens'])} tokens total · ~{fmt_short(avg_tok)} per run · {action}.",
            "members": st["members"],
        })

    abandoned = [
        s for s in sessions
        if s["message_count"] >= 300
        and s["outputs_count"] == 0
        and not (s.get("title") or "").startswith("Scheduled:")
    ]
    abandoned.sort(key=lambda s: s["estimated_tokens"], reverse=True)
    for s in abandoned[:5]:
        cleanups.append({
            "kind": "abandoned_thread",
            "level": "warn",
            "title": (s.get("title") or s["id"])[:80],
            "detail": f"{s['message_count']} messages · ~{fmt_short(s['estimated_tokens'])} tokens · 0 files shipped. Heavy thread with no output — review and close if done.",
            "members": [s],
        })

    return cleanups


def aggregate(sessions):
    agg = {
        "session_count": len(sessions),
        "running_count": sum(1 for s in sessions if s["status"] == "running"),
        "child_count": sum(1 for s in sessions if s["is_child"]),
        "top_level_count": sum(1 for s in sessions if not s["is_child"]),
        "total_messages": sum(s["message_count"] for s in sessions),
        "total_tool_calls": sum(s["tool_call_count"] for s in sessions),
        "total_subagents": sum(s["subagent_spawns"] for s in sessions),
        "total_outputs": sum(s["outputs_count"] for s in sessions),
        "total_errors": sum(s["error_count"] for s in sessions),
        "total_tokens_est": sum(s["estimated_tokens"] for s in sessions),
        "tool_breakdown": Counter(),
        "mcp_breakdown": Counter(),
        "skill_breakdown": Counter(),
        "subagent_breakdown": Counter(),
        "fileop_breakdown": Counter(),
        "output_type_breakdown": Counter(),
        "sessions_per_day": Counter(),
        "sessions_per_hour": Counter(),
        "sessions_per_dow": Counter(),
        "zero_output_sessions": 0,
        "errored_sessions": 0,
    }
    for s in sessions:
        for k, v in s["tool_breakdown"].items():
            agg["tool_breakdown"][k] += v
        for k, v in s["mcp_calls"].items():
            agg["mcp_breakdown"][friendly_mcp(k)] += v
        for k, v in s["skill_invocations"].items():
            agg["skill_breakdown"][k] += v
        for k, v in s["subagent_types"].items():
            agg["subagent_breakdown"][k] += v
        for k, v in s["file_ops"].items():
            agg["fileop_breakdown"][k] += v
        for k, v in s["outputs_by_type"].items():
            agg["output_type_breakdown"][k] += v
        if s["outputs_count"] == 0 and s["message_count"] >= 8:
            agg["zero_output_sessions"] += 1
        if s["error_count"] > 0:
            agg["errored_sessions"] += 1
        if s["modified"]:
            dt = datetime.fromtimestamp(s["modified"])
            agg["sessions_per_day"][dt.strftime("%Y-%m-%d")] += 1
            agg["sessions_per_hour"][dt.hour] += 1
            agg["sessions_per_dow"][dt.strftime("%a")] += 1
    agg["heavy_sessions"] = sorted(sessions, key=lambda s: s["estimated_tokens"], reverse=True)[:10]
    return agg


# ---------------------------------------------------------------------------
# Formatters
# ---------------------------------------------------------------------------

def fmt_int(n): return f"{int(n):,}"


def fmt_short(n):
    n = int(n)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


# ---------------------------------------------------------------------------
# HTML rendering
# ---------------------------------------------------------------------------

HTML_HEAD = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Nimbus</title>
<style>
:root { color-scheme: light; --bg:#fafaf9; --card:#ffffff; --border:#e7e5e4; --text:#1c1917; --muted:#78716c; --accent:#c2410c; --accent-bg:#fff7ed; --alert:#dc2626; --alert-bg:#fef2f2; --warn:#d97706; --warn-bg:#fffbeb; --ok:#059669; --ok-bg:#ecfdf5; }
* { box-sizing: border-box; }
body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Inter", system-ui, sans-serif; background: var(--bg); color: var(--text); font-size: 14px; line-height: 1.55; }
.wrap { padding: 28px 32px; max-width: 1200px; margin: 0 auto; }
h1 { font-size: 24px; margin: 0 0 6px; font-weight: 600; letter-spacing: -0.02em; }
.sub { color: var(--muted); font-size: 13px; margin-bottom: 28px; }
.kpi-row { display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin-bottom: 18px; }
.kpi { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 16px 18px; }
.kpi .label { font-size: 11px; text-transform: uppercase; letter-spacing: 0.6px; color: var(--muted); font-weight: 500; }
.kpi .value { font-size: 26px; font-weight: 600; margin-top: 6px; line-height: 1.1; }
.kpi .note { font-size: 11px; color: var(--muted); margin-top: 4px; }
.card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 20px 22px; margin-bottom: 14px; }
.card h2 { font-size: 15px; margin: 0 0 4px; font-weight: 600; letter-spacing: -0.005em; }
.card .desc { color: var(--muted); font-size: 12px; margin-bottom: 16px; }
.row { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; margin-bottom: 14px; }
.row-3 { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 14px; margin-bottom: 14px; }
@media (max-width: 920px) { .kpi-row, .row, .row-3 { grid-template-columns: 1fr 1fr; } }
@media (max-width: 600px) { .kpi-row, .row, .row-3 { grid-template-columns: 1fr; } .wrap { padding: 18px; } }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { padding: 8px 10px; text-align: left; border-bottom: 1px solid #f5f5f4; }
th { color: var(--muted); font-weight: 500; text-transform: uppercase; font-size: 11px; letter-spacing: 0.4px; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
.bar { background: var(--accent-bg); height: 6px; border-radius: 3px; position: relative; overflow: hidden; }
.bar-fill { background: var(--accent); height: 100%; }
.muted { color: var(--muted); font-size: 12px; }
.ws-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 12px; }
.ws-card { padding: 14px 16px; background: var(--bg); border: 1px solid var(--border); border-radius: 8px; }
.ws-card .ws-label { font-size: 13px; font-weight: 600; margin-bottom: 4px; }
.ws-card .ws-stats { font-size: 11px; color: var(--muted); line-height: 1.55; }
.ws-card .ws-bar { background: var(--accent-bg); height: 4px; border-radius: 2px; margin-top: 8px; overflow: hidden; }
.ws-card .ws-bar-fill { background: var(--accent); height: 100%; }
.cleanup-item { padding: 14px 16px; border: 1px solid var(--border); border-radius: 8px; margin-bottom: 10px; background: var(--card); }
.cleanup-item:last-child { margin-bottom: 0; }
.cleanup-item.alert { border-left: 3px solid var(--alert); background: var(--alert-bg); }
.cleanup-item.warn { border-left: 3px solid var(--warn); background: var(--warn-bg); }
.cleanup-item .ct-title { font-weight: 600; font-size: 13px; margin-bottom: 4px; }
.cleanup-item .ct-detail { font-size: 12px; color: var(--muted); margin-bottom: 10px; line-height: 1.5; }
.cleanup-item .ct-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.btn { font-size: 12px; padding: 6px 12px; border-radius: 6px; border: 1px solid var(--border); background: var(--card); color: var(--text); cursor: pointer; font-family: inherit; }
.btn:hover { background: #f5f5f4; }
.btn.primary { background: var(--accent); color: white; border-color: var(--accent); }
.btn.primary:hover { background: #9a3412; border-color: #9a3412; }
.btn.danger { color: var(--alert); border-color: var(--alert); background: white; }
.btn.danger:hover { background: var(--alert-bg); }
.btn.primary.danger { background: var(--alert); color: white; border-color: var(--alert); }
.btn.primary.danger:hover { background: #991b1b; border-color: #991b1b; color: white; }
.flag { padding: 12px 14px; border-radius: 8px; margin-bottom: 8px; font-size: 13px; line-height: 1.5; }
.flag:last-child { margin-bottom: 0; }
.flag.alert { background: var(--alert-bg); border-left: 3px solid var(--alert); }
.flag.warn { background: var(--warn-bg); border-left: 3px solid var(--warn); }
.flag.ok { background: var(--ok-bg); border-left: 3px solid var(--ok); }
.session-list { max-height: 380px; overflow-y: auto; padding-right: 4px; }
.session { display: flex; align-items: center; gap: 10px; padding: 9px 8px; border-bottom: 1px solid #f5f5f4; font-size: 13px; cursor: pointer; border-radius: 4px; transition: background 0.15s; }
.session:hover { background: var(--bg); }
.session.expanded { background: var(--bg); padding: 12px 8px; flex-wrap: wrap; }
.session:last-child { border-bottom: none; }
.pip { width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }
.pip.idle { background: #d6d3d1; }
.pip.running { background: var(--ok); box-shadow: 0 0 0 3px rgba(5,150,105,0.2); animation: pulse 1.6s infinite; }
.pip.unknown { background: #e7e5e4; }
@keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.5; } }
.session-title { flex: 1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.badge { font-size: 10px; padding: 2px 7px; border-radius: 4px; background: #f5f5f4; color: var(--muted); flex-shrink: 0; letter-spacing: 0.3px; }
.badge.child { background: var(--warn-bg); color: var(--warn); }
.session-details { display: none; flex-basis: 100%; margin-top: 10px; padding: 12px; background: var(--card); border: 1px solid var(--border); border-radius: 6px; font-size: 12px; }
.session.expanded .session-details { display: block; }
.session-details .id-row { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; }
.session-details code { background: #f5f5f4; padding: 3px 8px; border-radius: 4px; font-size: 11px; font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace; flex: 1; overflow-x: auto; white-space: nowrap; }
.session-details .stats { display: flex; gap: 18px; flex-wrap: wrap; margin-bottom: 10px; }
.session-details .stats span { font-size: 11px; color: var(--muted); }
.session-details .actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.toast { position: fixed; bottom: 24px; left: 50%; transform: translateX(-50%); background: var(--text); color: white; padding: 10px 18px; border-radius: 8px; font-size: 13px; opacity: 0; transition: opacity 0.3s; pointer-events: none; z-index: 1000; box-shadow: 0 4px 12px rgba(0,0,0,0.15); }
.toast.show { opacity: 1; }
.tip { padding: 12px 0; border-bottom: 1px solid #f5f5f4; font-size: 13px; line-height: 1.55; }
.tip:last-child { border-bottom: none; }
.tip-num { display: inline-block; width: 22px; height: 22px; line-height: 22px; text-align: center; background: var(--accent-bg); color: var(--accent); border-radius: 50%; font-size: 11px; font-weight: 600; margin-right: 10px; vertical-align: -2px; }
.note-block { font-size: 11px; color: var(--muted); margin-top: 14px; padding-top: 12px; border-top: 1px dashed var(--border); line-height: 1.55; }
.hero-card { background: linear-gradient(135deg, #1c1917 0%, #292524 100%); border-radius: 16px; padding: 32px 36px; margin-bottom: 24px; color: white; position: relative; overflow: hidden; }
.hero-bg-pattern { position: absolute; inset: 0; background-image: radial-gradient(circle at 30% 50%, rgba(194,65,12,0.18) 0%, transparent 50%), radial-gradient(circle at 70% 80%, rgba(220,38,38,0.12) 0%, transparent 50%); pointer-events: none; }
.hero-content { position: relative; z-index: 1; }
.hero-meta { display: flex; align-items: center; gap: 12px; margin-bottom: 16px; flex-wrap: wrap; }
.hero-level-badge { background: rgba(194,65,12,0.22); border: 1px solid rgba(194,65,12,0.55); color: #fed7aa; padding: 5px 14px; border-radius: 20px; font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.8px; }
.hero-level-desc { font-size: 13px; color: #a8a29e; }
.hero-class-name { font-size: 36px; font-weight: 600; margin: 0 0 10px; letter-spacing: -0.02em; color: #fff; line-height: 1.15; }
.hero-trait { font-size: 14px; color: #d6d3d1; font-style: italic; margin-bottom: 22px; line-height: 1.5; }
.hero-archetype-row { display: flex; align-items: center; gap: 18px; padding-top: 18px; border-top: 1px solid rgba(255,255,255,0.1); }
.hero-arche { flex: 1; }
.hero-arche-label { font-size: 10px; color: #78716c; text-transform: uppercase; letter-spacing: 0.6px; margin-bottom: 5px; font-weight: 600; }
.hero-arche-name { font-size: 17px; font-weight: 600; color: #fff; margin-bottom: 3px; }
.hero-arche-dnd { font-size: 11px; color: #fb923c; }
.hero-arche-tag { font-size: 11px; color: #a8a29e; margin-top: 4px; line-height: 1.4; }
.hero-arche-x { font-size: 24px; color: #57534e; font-weight: 300; padding: 0 8px; }
@media (max-width: 600px) { .hero-class-name { font-size: 26px; } .hero-archetype-row { flex-direction: column; gap: 10px; } .hero-arche-x { transform: rotate(90deg); padding: 4px 0; } }
.hero-actions { margin-top: 18px; }
.hero-share-btn { background: #C8FF00 !important; color: #0A0A0A !important; border-color: #C8FF00 !important; font-weight: 700; padding: 9px 18px !important; font-size: 13px !important; }
.hero-share-btn:hover { background: #b8e600 !important; border-color: #b8e600 !important; }
.share-modal-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,0.7); z-index: 2000; display: flex; align-items: center; justify-content: center; padding: 24px; }
.share-modal { background: #fff; border-radius: 12px; padding: 22px; max-width: 480px; width: 100%; max-height: 92vh; overflow-y: auto; box-shadow: 0 16px 48px rgba(0,0,0,0.3); }
.share-modal h3 { margin: 0 0 6px; font-size: 16px; font-weight: 600; }
.share-modal .share-desc { font-size: 12px; color: #78716c; margin-bottom: 16px; }
.share-modal .share-preview { background: transparent; border-radius: 10px; padding: 0; margin-bottom: 16px; }
.share-modal .share-preview svg { width: 100%; height: auto; display: block; border-radius: 6px; }
.share-modal .share-actions { display: flex; gap: 10px; justify-content: flex-end; }
.footer { color: var(--muted); font-size: 11px; text-align: center; margin-top: 28px; padding-bottom: 28px; }
canvas { max-height: 240px; }
.section-actions { display: flex; gap: 8px; margin-bottom: 14px; flex-wrap: wrap; }
</style>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.5.0/dist/chart.umd.js"></script>
</head><body><div class="wrap">
"""

HTML_TAIL = """
<div class="footer">
Nimbus · runs locally · no telemetry · token figures are estimates (~4 chars/token), not actual billed tokens.
</div>
</div></body></html>"""


def render_top_table(counter, label, value_label="count", limit=10):
    items = counter.most_common(limit)
    if not items:
        return f'<div class="muted">No {escape(label.lower())} recorded.</div>'
    max_v = items[0][1] or 1
    rows = []
    for name, v in items:
        pct = int(100 * v / max_v)
        rows.append(
            f'<tr><td>{escape(str(name))}</td>'
            f'<td class="num">{fmt_int(v)}</td>'
            f'<td><div class="bar"><div class="bar-fill" style="width:{pct}%"></div></div></td></tr>'
        )
    return (
        f'<table><thead><tr><th>{escape(label)}</th><th class="num">{escape(value_label)}</th><th></th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table>'
    )


def render_recent_list(sessions, limit=30):
    if not sessions:
        return '<div class="muted">No sessions.</div>'
    rows = []
    for s in sessions[:limit]:
        title = escape(s.get("title") or s["id"])
        status = s.get("status") if s.get("status") in ("running", "idle") else "unknown"
        badge = '<span class="badge child">sub</span>' if s["is_child"] else ""
        toks = fmt_short(s["estimated_tokens"])
        sid = escape(s["id"])
        meta = f'<span class="muted" style="margin-left:6px;font-size:11px">{s["message_count"]} msg · ~{toks} tok</span>'
        safe_title = (s.get("title") or s["id"]).replace("'", "\\'").replace("\\", "\\\\")
        details = (
            f'<div class="session-details">'
            f'<div class="stats">'
            f'<span><strong>{s["message_count"]}</strong> messages</span>'
            f'<span><strong>{s["tool_call_count"]}</strong> tool calls</span>'
            f'<span><strong>{s["outputs_count"]}</strong> output files</span>'
            f'<span><strong>~{toks}</strong> est. tokens</span>'
            f'<span><strong>{s["error_count"]}</strong> errors</span>'
            f'</div>'
            f'<div class="id-row"><span class="muted">Session ID:</span> <code>{sid}</code></div>'
            f'<div class="actions">'
            f'<button class="btn primary" onclick="event.stopPropagation();askChat(\'Coach action: show details for session {sid}\')">Ask coach to summarise</button>'
            f'<button class="btn" onclick="event.stopPropagation();copyText(\'{safe_title}\', \'Copied title — paste into Cowork sidebar search\')">Copy title for search</button>'
            f'</div>'
            f'</div>'
        )
        rows.append(
            f'<div class="session" onclick="toggleSession(this)">'
            f'<div class="pip {status}"></div>'
            f'<div class="session-title">{title}{meta}</div>{badge}'
            f'{details}</div>'
        )
    return f'<div class="session-list">{"".join(rows)}</div>'


def render_heavy_table(sessions):
    rows = []
    for s in sessions:
        rows.append(
            f'<tr><td>{escape(s.get("title") or s["id"])}</td>'
            f'<td class="num">{fmt_int(s["message_count"])}</td>'
            f'<td class="num">{fmt_int(s["tool_call_count"])}</td>'
            f'<td class="num">{fmt_int(s["outputs_count"])}</td>'
            f'<td class="num">{fmt_short(s["estimated_tokens"])}</td></tr>'
        )
    return (
        '<table><thead><tr>'
        '<th>Session</th><th class="num">Messages</th><th class="num">Tool calls</th>'
        '<th class="num">Outputs</th><th class="num">Est. tokens</th>'
        '</tr></thead><tbody>' + "".join(rows) + "</tbody></table>"
    )


def render_workstreams_card(streams):
    if not streams:
        return '<div class="muted">No workstreams detected.</div>'
    items = sorted(streams.items(), key=lambda kv: kv[1]["tokens"], reverse=True)
    max_t = items[0][1]["tokens"] or 1
    cards = []
    for label, st in items:
        pct = int(100 * st["tokens"] / max_t) if max_t else 0
        cards.append(
            f'<div class="ws-card">'
            f'<div class="ws-label">{escape(label)}</div>'
            f'<div class="ws-stats">{st["sessions"]} sessions · {fmt_short(st["messages"])} msg · ~{fmt_short(st["tokens"])} tokens · {st["outputs"]} outputs</div>'
            f'<div class="ws-bar"><div class="ws-bar-fill" style="width:{pct}%"></div></div>'
            f'</div>'
        )
    return f'<div class="ws-grid">{"".join(cards)}</div>'


def render_cleanups(cleanups):
    if not cleanups:
        return '<div class="flag ok">Nothing obvious to clean up. Your usage looks balanced.</div>'
    items = []
    for c in cleanups:
        actions = []
        if c.get("kind") == "scheduled_task":
            name = c["name"]
            actions.append(f'<button class="btn primary danger" onclick="askChat(\'Coach action: disable scheduled task {name}\')">Disable this task</button>')
            actions.append(f'<button class="btn" onclick="askChat(\'Coach action: reduce frequency of scheduled task {name} to weekly\')">Reduce to weekly</button>')
            actions.append(f'<button class="btn" onclick="askChat(\'Coach action: audit prompt for scheduled task {name}\')">Audit prompt</button>')
            actions.append(f'<button class="btn" onclick="askChat(\'Coach action: show recent runs of scheduled task {name}\')">Show recent runs</button>')
        elif c.get("kind") == "abandoned_thread":
            sid = c["members"][0]["id"] if c.get("members") else ""
            title = c["title"].replace("'", "\\'").replace("\\", "\\\\")
            if sid:
                actions.append(f'<button class="btn primary" onclick="askChat(\'Coach action: show details for session {sid}\')">Ask coach to summarise</button>')
                actions.append(f'<button class="btn" onclick="copyText(\'{title}\', \'Copied title — paste into Cowork sidebar search to find this chat\')">Copy title for search</button>')
        items.append(
            f'<div class="cleanup-item {c["level"]}">'
            f'<div class="ct-title">{escape(c["title"])}</div>'
            f'<div class="ct-detail">{escape(c["detail"])}</div>'
            f'<div class="ct-actions">{"".join(actions)}</div>'
            f'</div>'
        )
    return "".join(items)


def render_findings(agg, dupes):
    flags = []
    if agg["running_count"] >= 3:
        flags.append(("warn", f"{agg['running_count']} sessions are still marked 'running'. If you did not start those yourself, some may be stuck — worth ending them."))
    child_ratio = agg["child_count"] / agg["session_count"] if agg["session_count"] else 0
    if child_ratio > 0.4:
        flags.append(("warn", f"{int(child_ratio*100)}% of sessions are sub-agents. Agent-heavy workflows burn budget faster than single-thread chats."))
    elif agg["session_count"] > 30 and child_ratio < 0.1:
        flags.append(("ok", f"Low sub-agent ratio ({int(child_ratio*100)}%). Most work stays in single threads, which is efficient."))
    if agg["zero_output_sessions"] >= 5:
        flags.append(("alert", f"{agg['zero_output_sessions']} sessions had 8+ messages but produced no output files. Often conversation; sometimes wasted runs."))
    if agg["errored_sessions"] >= 3:
        flags.append(("alert", f"{agg['errored_sessions']} sessions hit tool errors. Patterns of failure usually mean a connector is misbehaving."))
    for g in dupes[:4]:
        examples = ", ".join('"' + escape((m.get('title') or m['id'])[:50]) + '"' for m in g["members"][:3])
        flags.append(("alert", f"{len(g['members'])} sessions look like the same recurring work: {escape(g['theme'])} (e.g. {examples}). Reusing one thread per topic saves context."))
    if not flags:
        flags.append(("ok", "Nothing flagged. Your session pattern looks clean."))
    return "".join(f'<div class="flag {lvl}">{msg}</div>' for lvl, msg in flags)


def daily_chart_data(agg, days=30):
    today = datetime.now().date()
    labels, data = [], []
    for i in range(days - 1, -1, -1):
        d = today - timedelta(days=i)
        labels.append(d.strftime("%b %d"))
        data.append(agg["sessions_per_day"].get(d.strftime("%Y-%m-%d"), 0))
    return labels, data


def dow_chart_data(agg):
    dow = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    return dow, [agg["sessions_per_dow"].get(d, 0) for d in dow]


def build_html(sessions, agg, dupes, streams, cleanups):
    sessions_sorted = sorted(sessions, key=lambda s: s["modified"] or 0, reverse=True)
    daily_labels, daily_data = daily_chart_data(agg)
    dow_labels, dow_data = dow_chart_data(agg)

    parts = [HTML_HEAD]
    parts.append('<h1>Nimbus</h1>')
    parts.append(
        f'<div class="sub">Analysed {fmt_int(agg["session_count"])} local sessions · '
        f'generated {datetime.now().strftime("%Y-%m-%d %H:%M")} · '
        f'token figures are estimates.</div>'
    )

    # Hero — class, level, archetype pair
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
    parts.append('<div class="hero-card">')
    parts.append('<div class="hero-bg-pattern"></div>')
    parts.append('<div class="hero-content">')
    parts.append('<div class="hero-meta">')
    parts.append(f'<span class="hero-level-badge">{escape(classy["level"])}</span>')
    parts.append(f'<span class="hero-level-desc">{escape(classy["level_description"])}</span>')
    parts.append('</div>')
    parts.append(f'<h2 class="hero-class-name">{escape(classy["class_name"])}</h2>')
    parts.append(f'<div class="hero-trait">{escape(classy["class_trait"])}</div>')
    parts.append('<div class="hero-archetype-row">')
    parts.append('<div class="hero-arche">')
    parts.append('<div class="hero-arche-label">Primary</div>')
    parts.append(f'<div class="hero-arche-name">The {escape(classy["primary"])}</div>')
    parts.append(f'<div class="hero-arche-dnd">{escape(classy["primary_dnd"])}</div>')
    parts.append(f'<div class="hero-arche-tag">{escape(classy["primary_tagline"])}</div>')
    parts.append('</div>')
    parts.append('<div class="hero-arche-x">×</div>')
    parts.append('<div class="hero-arche">')
    parts.append('<div class="hero-arche-label">Secondary</div>')
    parts.append(f'<div class="hero-arche-name">The {escape(classy["secondary"])}</div>')
    parts.append(f'<div class="hero-arche-dnd">{escape(classy["secondary_dnd"])}</div>')
    parts.append(f'<div class="hero-arche-tag">{escape(classy["secondary_tagline"])}</div>')
    parts.append('</div>')
    parts.append('</div>')
    parts.append('<div class="hero-actions">')
    parts.append('<button class="btn primary hero-share-btn" onclick="showShareCard()">Share my card</button>')
    parts.append('</div>')
    parts.append('</div>')
    parts.append('</div>')

    share_svg = classification.render_share_card_svg(classy)
    parts.append('<div id="coach-share-card-svg" style="display:none">' + share_svg + '</div>')

    # Top action bar
    parts.append('<div class="section-actions">')
    parts.append('<button class="btn primary" onclick="askChat(\'Coach action: cleanup walkthrough\')">Run guided cleanup with coach</button>')
    parts.append('<button class="btn" onclick="askChat(\'Refresh coach dashboard\')">Refresh data</button>')
    parts.append('</div>')

    # KPIs
    parts.append('<div class="kpi-row">')
    parts.append(f'<div class="kpi"><div class="label">Sessions</div><div class="value">{fmt_int(agg["session_count"])}</div><div class="note">total analysed</div></div>')
    parts.append(f'<div class="kpi"><div class="label">Messages</div><div class="value">{fmt_short(agg["total_messages"])}</div><div class="note">across all sessions</div></div>')
    parts.append(f'<div class="kpi"><div class="label">Tool calls</div><div class="value">{fmt_short(agg["total_tool_calls"])}</div><div class="note">read/write/search/MCP</div></div>')
    parts.append(f'<div class="kpi"><div class="label">Outputs</div><div class="value">{fmt_short(agg["total_outputs"])}</div><div class="note">files produced</div></div>')
    parts.append(f'<div class="kpi"><div class="label">Est. tokens</div><div class="value">~{fmt_short(agg["total_tokens_est"])}</div><div class="note">char-based proxy</div></div>')
    parts.append('</div>')

    # Workstreams
    parts.append('<div class="card"><h2>Workstreams</h2>')
    parts.append('<div class="desc">Sessions grouped by category. The biggest bars are the biggest cost centres in your AI usage. Edit <code>workstreams.yaml</code> to add custom categories.</div>')
    parts.append(render_workstreams_card(streams))
    parts.append('</div>')

    # Recommended actions
    parts.append('<div class="card"><h2>Recommended actions</h2>')
    parts.append('<div class="desc">Specific things to audit, fix, or close. Action buttons hand the work to your chat agent, which has the MCP access to execute.</div>')
    parts.append(render_cleanups(cleanups))
    parts.append('</div>')

    # Hygiene findings
    parts.append('<div class="card"><h2>Hygiene findings</h2>')
    parts.append('<div class="desc">Patterns detected across your sessions.</div>')
    parts.append(render_findings(agg, dupes))
    parts.append('</div>')

    # Activity charts
    parts.append('<div class="row">')
    parts.append('<div class="card"><h2>Sessions per day</h2><div class="desc">Last 30 days.</div><canvas id="dailyChart"></canvas></div>')
    parts.append('<div class="card"><h2>By day of week</h2><div class="desc">Your weekly pattern.</div><canvas id="dowChart"></canvas></div>')
    parts.append('</div>')

    # Tool / MCP / Skill
    parts.append('<div class="row-3">')
    parts.append(f'<div class="card"><h2>Top tools</h2><div class="desc">What you reach for.</div>{render_top_table(agg["tool_breakdown"], "Tool", "calls", 8)}</div>')
    parts.append(f'<div class="card"><h2>MCPs used</h2><div class="desc">Connector traffic.</div>{render_top_table(agg["mcp_breakdown"], "MCP server", "calls", 8)}</div>')
    parts.append(f'<div class="card"><h2>Skills invoked</h2><div class="desc">Workflows triggered.</div>{render_top_table(agg["skill_breakdown"], "Skill", "uses", 8)}</div>')
    parts.append('</div>')

    # Sub-agents and outputs
    parts.append('<div class="row">')
    parts.append(f'<div class="card"><h2>Sub-agent spawns</h2><div class="desc">Which agent types you delegate to.</div>{render_top_table(agg["subagent_breakdown"], "Agent type", "spawns", 8)}</div>')
    parts.append(f'<div class="card"><h2>Output file types</h2><div class="desc">What you shipped.</div>{render_top_table(agg["output_type_breakdown"], "Extension", "files", 8)}</div>')
    parts.append('</div>')

    # Recent + heaviest
    parts.append('<div class="row">')
    parts.append(f'<div class="card"><h2>Recent sessions</h2><div class="desc">Newest first. Click any row for details.</div>{render_recent_list(sessions_sorted, 30)}</div>')
    parts.append(f'<div class="card"><h2>Heaviest sessions (est.)</h2><div class="desc">Sorted by estimated tokens.</div>{render_heavy_table(agg["heavy_sessions"])}</div>')
    parts.append('</div>')

    # Tips
    parts.append('<div class="card"><h2>Budget tips</h2>')
    parts.append('<div class="tip"><span class="tip-num">1</span><strong>Don\'t mix unrelated work into one long thread.</strong> Every turn carries the entire prior context. A 50-message thread costs roughly 50&times; more per new message than a fresh one.</div>')
    parts.append('<div class="tip"><span class="tip-num">2</span><strong>Close stale sessions instead of resuming.</strong> Resuming reloads the whole history.</div>')
    parts.append('<div class="tip"><span class="tip-num">3</span><strong>Use a fresh chat for grunt work.</strong> Quick lookups deserve short threads.</div>')
    parts.append('<div class="tip"><span class="tip-num">4</span><strong>Watch sub-agents.</strong> Agents that spawn agents compound usage fast.</div>')
    parts.append('<div class="tip"><span class="tip-num">5</span><strong>Heavy outputs cost extra.</strong> Long reports and bulk file rewrites all add to the bill.</div>')
    parts.append('<div class="note-block">All figures derived from local session files. Anthropic does not expose actual billed tokens; everything here is a behavioural proxy. Works on free and paid plans.</div>')
    parts.append('</div>')

    # Chart data + scripts
    chart_data = {"daily": {"labels": daily_labels, "data": daily_data}, "dow": {"labels": dow_labels, "data": dow_data}}
    parts.append('<script>')
    parts.append(f'const DATA = {json.dumps(chart_data)};')
    parts.append("""
function bar(id, labels, data, opts) {
  const ctx = document.getElementById(id);
  if (!ctx || !window.Chart) return;
  new Chart(ctx, {
    type: 'bar',
    data: { labels, datasets: [{ data, backgroundColor: '#c2410c', borderRadius: 4, barThickness: opts.thick || 14 }] },
    options: {
      plugins: { legend: { display: false }, tooltip: { displayColors: false } },
      scales: {
        x: { ticks: { color: '#78716c', font: { size: 11 }, maxRotation: 0, autoSkip: true }, grid: { display: false } },
        y: { beginAtZero: true, ticks: { precision: 0, color: '#78716c' }, grid: { color: '#f5f5f4' } }
      }
    }
  });
}
bar('dailyChart', DATA.daily.labels, DATA.daily.data, { thick: 8 });
bar('dowChart', DATA.dow.labels, DATA.dow.data, { thick: 28 });

function toggleSession(el) { el.classList.toggle('expanded'); }

function showToast(msg) {
  let t = document.getElementById('coach-toast');
  if (!t) {
    t = document.createElement('div');
    t.id = 'coach-toast';
    t.className = 'toast';
    document.body.appendChild(t);
  }
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(t._hideTimer);
  t._hideTimer = setTimeout(() => t.classList.remove('show'), 2200);
}

function copyText(text, successMsg) {
  navigator.clipboard.writeText(text).then(
    () => showToast(successMsg || 'Copied'),
    () => showToast('Could not copy — select the text manually')
  );
}

function askChat(prompt) {
  const candidates = [
    typeof window.sendPrompt === 'function' ? window.sendPrompt : null,
    window.cowork && typeof window.cowork.sendPrompt === 'function' ? window.cowork.sendPrompt : null,
    window.parent && typeof window.parent.sendPrompt === 'function' ? window.parent.sendPrompt : null,
  ];
  const fn = candidates.find(Boolean);
  if (fn) {
    try { fn(prompt); showToast('Sent to coach. Watch chat for the response.'); return; } catch (e) {}
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(prompt).then(
      () => showToast('Prompt copied. Paste in chat (Ctrl+V) to run.'),
      () => { if (!legacyCopy(prompt)) showPromptModal(prompt); }
    );
    return;
  }
  if (!legacyCopy(prompt)) showPromptModal(prompt);
}

function legacyCopy(text) {
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.left = '-9999px';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand && document.execCommand('copy');
    document.body.removeChild(ta);
    if (ok) { showToast('Prompt copied. Paste in chat (Ctrl+V) to run.'); return true; }
  } catch (e) {}
  return false;
}

function showShareCard() {
  const src = document.getElementById('coach-share-card-svg');
  if (!src) return;

  const backdrop = document.createElement('div');
  backdrop.className = 'share-modal-backdrop';
  backdrop.addEventListener('click', () => backdrop.remove());

  const modal = document.createElement('div');
  modal.className = 'share-modal';
  modal.addEventListener('click', (e) => e.stopPropagation());

  const heading = document.createElement('h3');
  heading.textContent = 'Your Nimbus card';

  const desc = document.createElement('div');
  desc.className = 'share-desc';
  desc.textContent = 'Download SVG instantly, or click "Save PNG (via coach)" to have the coach render a 1080x1350 PNG to your Documents folder using resvg-py.';

  const preview = document.createElement('div');
  preview.className = 'share-preview';
  const originalSvg = src.querySelector('svg');
  if (originalSvg) {
    const clonedSvg = originalSvg.cloneNode(true);
    clonedSvg.removeAttribute('width');
    clonedSvg.removeAttribute('height');
    clonedSvg.style.width = '100%';
    clonedSvg.style.height = 'auto';
    clonedSvg.style.display = 'block';
    // Rewrite gradient IDs so they don't collide with the hidden original SVG's gradient
    const uniqueSuffix = 'preview-' + Math.random().toString(36).slice(2, 9);
    const gradients = clonedSvg.querySelectorAll('linearGradient, radialGradient');
    const idMap = {};
    gradients.forEach(g => {
      const oldId = g.getAttribute('id');
      if (oldId) {
        const newId = oldId + '-' + uniqueSuffix;
        idMap[oldId] = newId;
        g.setAttribute('id', newId);
      }
    });
    // Update url(#...) references throughout the cloned tree
    const allEls = clonedSvg.querySelectorAll('*');
    allEls.forEach(el => {
      ['fill', 'stroke'].forEach(attr => {
        const v = el.getAttribute(attr);
        if (v && v.startsWith('url(#')) {
          const refId = v.slice(5, -1);
          if (idMap[refId]) {
            el.setAttribute(attr, 'url(#' + idMap[refId] + ')');
          }
        }
      });
    });
    preview.appendChild(clonedSvg);
  } else {
    preview.textContent = 'Could not load card preview.';
  }

  const actions = document.createElement('div');
  actions.className = 'share-actions';

  const closeBtn = document.createElement('button');
  closeBtn.className = 'btn';
  closeBtn.textContent = 'Close';
  closeBtn.addEventListener('click', () => backdrop.remove());

  const dlSvgBtn = document.createElement('button');
  dlSvgBtn.className = 'btn';
  dlSvgBtn.textContent = 'Download SVG';
  dlSvgBtn.addEventListener('click', downloadShareCardSVG);

  const dlPngBtn = document.createElement('button');
  dlPngBtn.className = 'btn primary';
  dlPngBtn.textContent = 'Save PNG (via coach)';
  dlPngBtn.addEventListener('click', () => {
    askChat('Coach action: save my Nimbus card as PNG');
    backdrop.remove();
  });

  actions.appendChild(closeBtn);
  actions.appendChild(dlSvgBtn);
  actions.appendChild(dlPngBtn);

  modal.appendChild(heading);
  modal.appendChild(desc);
  modal.appendChild(preview);
  modal.appendChild(actions);
  backdrop.appendChild(modal);
  document.body.appendChild(backdrop);
}

function downloadShareCardSVG() {
  const src = document.getElementById('coach-share-card-svg');
  if (!src) return;
  const svgEl = src.querySelector('svg');
  if (!svgEl) { showToast('No card to download'); return; }
  const data = new XMLSerializer().serializeToString(svgEl);
  const blob = new Blob([data], { type: 'image/svg+xml;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = 'nimbus-card.svg';
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  showToast('SVG downloaded');
}

function downloadShareCard() {
  const src = document.getElementById('coach-share-card-svg');
  if (!src) return;
  const svgEl = src.querySelector('svg');
  if (!svgEl) { showToast('No card to render'); return; }
  const serialized = new XMLSerializer().serializeToString(svgEl);
  const svgBlob = new Blob([serialized], { type: 'image/svg+xml;charset=utf-8' });
  const url = URL.createObjectURL(svgBlob);
  const img = new Image();
  img.onload = function () {
    try {
      const canvas = document.createElement('canvas');
      canvas.width = 1080; canvas.height = 1350;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = '#C8FF00';
      ctx.fillRect(0, 0, 1080, 1350);
      ctx.drawImage(img, 0, 0, 1080, 1350);
      URL.revokeObjectURL(url);
      canvas.toBlob(function (blob) {
        if (!blob) { showToast('PNG export failed. Use Download SVG instead.'); return; }
        const link = document.createElement('a');
        link.href = URL.createObjectURL(blob);
        link.download = 'nimbus-card.png';
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
        showToast('Card downloaded as PNG');
      }, 'image/png');
    } catch (e) {
      showToast('PNG export blocked by browser. Use Download SVG instead.');
    }
  };
  img.onerror = function () {
    URL.revokeObjectURL(url);
    showToast('PNG export blocked. Use Download SVG instead.');
  };
  img.src = url;
}

function showPromptModal(prompt) {
  let modal = document.getElementById('coach-modal');
  if (modal) modal.remove();
  modal = document.createElement('div');
  modal.id = 'coach-modal';
  modal.style.cssText = 'position:fixed;inset:0;background:rgba(28,25,23,0.55);z-index:2000;display:flex;align-items:center;justify-content:center;padding:24px;';
  modal.innerHTML = '<div style="background:#fff;border-radius:12px;padding:22px;max-width:560px;width:100%;box-shadow:0 12px 40px rgba(0,0,0,0.25);" onclick="event.stopPropagation()">' +
    '<div style="font-weight:600;font-size:15px;margin-bottom:6px;">Copy this prompt to chat</div>' +
    '<div style="font-size:12px;color:#78716c;margin-bottom:12px;">The text below is pre-selected. Press Ctrl+C (or Cmd+C) to copy, then paste into Cowork chat. The coach will recognise and run it.</div>' +
    '<textarea id="coach-modal-text" readonly style="width:100%;height:88px;padding:10px;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;border:1px solid #e7e5e4;border-radius:8px;resize:none;box-sizing:border-box;"></textarea>' +
    '<div style="margin-top:12px;display:flex;justify-content:flex-end;gap:8px;">' +
    '<button id="coach-modal-close" style="padding:7px 14px;border:1px solid #e7e5e4;border-radius:6px;background:#fff;cursor:pointer;font-size:13px;font-family:inherit;">Close</button>' +
    '</div></div>';
  modal.onclick = () => modal.remove();
  document.body.appendChild(modal);
  document.getElementById('coach-modal-close').onclick = () => modal.remove();
  const ta = document.getElementById('coach-modal-text');
  ta.value = prompt;
  setTimeout(() => { ta.focus(); ta.select(); }, 30);
}
""")
    parts.append('</script>')
    parts.append(HTML_TAIL)
    return "".join(parts)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    p = argparse.ArgumentParser(description="Cowork Coach analyzer.")
    p.add_argument("--sessions-dir", type=Path, default=None, help="Override the autodetected sessions root.")
    p.add_argument("--output", type=Path, default=None, help="Where to write the HTML dashboard.")
    p.add_argument("--since", type=int, default=0, help="Only analyse sessions modified in the last N days.")
    p.add_argument("--limit", type=int, default=0, help="Cap the number of sessions analysed.")
    p.add_argument("--verbose", action="store_true", help="Print per-session progress.")
    p.add_argument("--workstreams", type=Path, default=None, help="Override the workstreams.yaml path.")
    args = p.parse_args()

    root = args.sessions_dir or default_sessions_dir()
    if not root.exists():
        print(f"[!] Cowork sessions folder not found at: {root}", file=sys.stderr)
        print(f"    Try --sessions-dir with the right path. Common locations:", file=sys.stderr)
        for c in candidate_sessions_dirs():
            print(f"      - {c}", file=sys.stderr)
        sys.exit(1)

    script_dir = Path(__file__).resolve().parent
    workstreams_path = args.workstreams or (script_dir / "workstreams.yaml")
    rules = load_workstreams(workstreams_path)
    if not rules and args.verbose:
        print(f"[!] No workstream rules loaded from {workstreams_path}; everything will fall into 'Ad-hoc / Other'.")

    output = args.output or (script_dir / "coach.html")

    print(f"[*] Scanning {root}")
    dirs = list(find_session_dirs(root))
    print(f"[*] Found {len(dirs)} session directories.")
    if args.limit:
        dirs = dirs[: args.limit]
    cutoff = datetime.now().timestamp() - (args.since * 86400) if args.since else None

    sessions = []
    for i, sd in enumerate(dirs, 1):
        try:
            rec = analyse_session(sd)
        except Exception as e:
            if args.verbose:
                print(f"    skipped {sd.name}: {e}")
            continue
        if cutoff and (rec["modified"] or 0) < cutoff:
            continue
        sessions.append(rec)
        if args.verbose and i % 20 == 0:
            print(f"    analysed {i}/{len(dirs)}")

    if not sessions:
        print("[!] No sessions to analyse.", file=sys.stderr)
        sys.exit(2)

    print(f"[*] Aggregating {len(sessions)} sessions.")
    agg = aggregate(sessions)
    dupes = cluster_duplicates(sessions)
    streams = build_workstreams(sessions, rules)
    cleanups = find_cleanups(sessions)
    html = build_html(sessions, agg, dupes, streams, cleanups)

    output.write_text(html, encoding="utf-8")
    size_kb = output.stat().st_size / 1024
    print(f"[OK] Wrote {output} ({size_kb:.1f} KB).")


if __name__ == "__main__":
    main()
