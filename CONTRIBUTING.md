# Contributing to Nimbus

Welcome. Nimbus is small and the code is short — you can read all of `server/` in 20 minutes.

## Quick start

1. Clone the repo.
2. `pip install -r requirements.txt`
3. Install the plugin folder into Cowork's plugin manager (drag the folder or zip it first).
4. Edit, reload the plugin in Cowork, test.

## Project layout

```
.
├── .claude-plugin/plugin.json    plugin manifest
├── .mcp.json                     MCP server launch config
├── server/
│   ├── server.py                 MCP server entry — defines tools
│   ├── analyzer.py               session parsing, aggregation, HTML rendering
│   ├── classification.py         12 archetypes, 132 fusion classes, share card SVG
│   └── workstreams.yaml          editable keyword rules for workstream classification
├── skills/nimbus_fly/SKILL.md    chat-agent skill — routing for /nimbus_fly + Coach actions
├── docs/                         sample card images for the README
└── README.md
```

## What to work on

- **Workstream classification** — currently keyword matching against session titles. Embeddings or LLM-based clustering would be a clear upgrade.
- **Archetype scoring** — weights in `classification.py:score_archetypes` are calibrated to one user. Need broader testing.
- **Stories aspect ratio** — `render_share_card_svg` produces 1080×1350 for Instagram/LinkedIn feed. A second renderer for 1080×1920 Stories would unlock a different surface.
- **Better icons** — current archetype icons are hand-drawn SVG. A designer could replace them with proper line art.
- **Cross-platform path detection** — `candidate_sessions_dirs()` handles Windows (Store + regular), macOS, Linux. Edge cases like portable Python installs may need more.

## PR guidelines

- Keep PRs small and focused. One concern per PR.
- No new runtime dependencies without discussion. `mcp` and `resvg-py` are it.
- All paths must work cross-platform. No hard-coded Windows or Unix paths in core logic.
- Privacy is a hard line: no network calls from the MCP server, no telemetry, no analytics.

## Issues

Helpful issue reports include:
- Your OS and Python version.
- Cowork build number (Settings → About).
- A sanitised sample of the JSONL transcript line that breaks parsing, if relevant.

## Licence

By contributing, you agree your contributions are licensed under MIT (same as the rest of the project).
