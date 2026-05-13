---
name: nimbus_fly
description: Cowork usage manager. Generates a local-data dashboard with workstreams, recommended actions, and per-session details by calling the bundled nimbus MCP server. Trigger on "/nimbus_fly", "Cowork coach", "show my Cowork usage", "what am I spending tokens on", "audit my scheduled tasks", "Cowork hygiene check", "where is my AI time going". Also trigger when a "Coach action: ..." prompt arrives from the dashboard artifact (disable/audit/summarise/save-card actions).
---

# Coach — Cowork usage manager

This plugin ships an MCP server with native filesystem access. The chat agent never tries to read session files directly — it always calls the MCP server's tools.

## When invoked via `/nimbus_fly` or equivalent

1. Call `mcp__nimbus__refresh_dashboard()`. This returns a complete self-contained HTML document for the dashboard.
2. Write the returned HTML to a file the artifact tools can read. The cleanest path is the user's outputs folder, e.g. `/tmp/coach-dashboard.html` on Linux/macOS or the equivalent temp path on Windows. If a `Marketing` or `CEO` workspace folder is mounted, write there instead so the file persists.
3. Create or update a Cowork artifact with id `nimbus-dashboard`:
   - On first invocation in this chat: call `mcp__cowork__create_artifact` with that id, the HTML path, and a short description.
   - On subsequent invocations (e.g. user says "refresh coach"): call `mcp__cowork__update_artifact` with the same id and a one-line `update_summary`.
4. In chat, send a short 2–4 sentence summary highlighting the biggest finding (top workstream by tokens, top recommended action, anything anomalous). Do not list every session — the dashboard shows everything.

## When a `Coach action: ...` prompt arrives

The dashboard's action buttons copy a structured prompt to the user's clipboard via a modal. When the user pastes that prompt into chat, you handle it.

### `Coach action: show details for session <id>`

Call `mcp__nimbus__get_session_details(session_id="<id>")`. Pass through the returned summary to the user in chat. Recommend keep/archive/continue based on the stats.

### `Coach action: audit prompt for scheduled task <name>`

Call `mcp__nimbus__audit_scheduled_task(task_name="<name>")`. The result includes the full prompt body. Critique it for the user in chat:
- What context is loading unnecessarily?
- Are there workflow file Reads that could be inlined?
- Is the task targeting a feature that no longer exists (like a deprecated LinkedIn feature)?
- Is the cron frequency justified, or could it run less often?
- Could a lighter model be used for grunt work?

Offer concrete edits. Only apply edits with explicit user confirmation, via `mcp__scheduled-tasks__update_scheduled_task`.

### `Coach action: disable scheduled task <name>`

1. Call `mcp__scheduled-tasks__list_scheduled_tasks` to confirm the task exists. Match by taskId.
2. Tell the user: "About to disable scheduled task `<name>`. Proceed? (yes/no)"
3. On explicit "yes": call `mcp__scheduled-tasks__update_scheduled_task` with `taskId=<id>` and `enabled=false`.
4. Confirm completion. Suggest re-running /coach to see the impact.

### `Coach action: reduce frequency of scheduled task <name> to weekly`

1. Look up the current cron via `list_scheduled_tasks`.
2. Propose explicit new cron (e.g. "Current: every day at 10am. New: Mondays only at 10am.") and confirm.
3. On confirmation, call `update_scheduled_task` with the new `cronExpression`.

### `Coach action: show recent runs of scheduled task <name>`

The scheduled-tasks MCP does not currently surface per-run history. Instead:
1. Call `mcp__nimbus__list_my_sessions(limit=200)` and filter for sessions whose title starts with `Scheduled: <name>`.
2. Return the most recent 5–10 with their per-run token cost and error count. This is the closest proxy to "recent runs".


### `Coach action: save my Nimbus card as PNG`

Call `mcp__nimbus__save_share_card_png(name_label="<user's first name>")`. Pass the user's name if you know it (otherwise default works). The tool re-runs classification, generates the SVG, converts to PNG via resvg-py, and writes the file to the user's Documents (falling back to Desktop or home).

After the tool returns, surface the saved path to the user in chat — they open it directly. If the tool returned an ERROR about resvg-py not being installed, tell them: "PNG export needs `pip install resvg-py`. It ships pre-built wheels for Windows, macOS, and Linux so it just works on any platform."

### `Coach action: cleanup walkthrough`

Walk the user through the top recommended actions one by one. For each:
1. Show the finding.
2. Ask: keep / disable / reduce / audit / skip.
3. Execute their choice using the appropriate flow above.
4. Move to next.

## Rules

- **Never disable, modify, or delete without explicit confirmation.** Even if a button was clicked. Surface what is about to happen and wait for an explicit yes.
- **Keep chat output short.** The dashboard carries detail; chat is for confirmations and short critiques.
- **If an MCP call fails, surface the actual error verbatim.** Do not retry silently.
- **After any data-changing action, tell the user the dashboard is now stale until they re-run /coach.**

## Sessions folder not found

If `refresh_dashboard` returns an error mentioning the sessions folder was not found, the MCP server's path detection missed your install. Tell the user the literal error message and ask them where their Cowork data lives. Common locations on Windows:

- `%LOCALAPPDATA%\Packages\Claude_<id>\LocalCache\Roaming\Claude\local-agent-mode-sessions` (Microsoft Store install)
- `%APPDATA%\Claude\local-agent-mode-sessions` (regular install)

If those exist but are empty from the MCP server's view, that's a Windows package isolation issue and we need to investigate.

## File reference

- `${CLAUDE_PLUGIN_ROOT}/server/server.py` — MCP server entry. Launched by Cowork via `.mcp.json`.
- `${CLAUDE_PLUGIN_ROOT}/server/analyzer.py` — analytics logic (path discovery, transcript parsing, aggregation, dupe clustering, cleanup recommendations, HTML rendering).
- `${CLAUDE_PLUGIN_ROOT}/server/workstreams.yaml` — workstream classification rules. Users can edit to add custom categories; takes effect on next /coach.
