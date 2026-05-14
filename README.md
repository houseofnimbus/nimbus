# Nimbus

A Cowork plugin that turns your Claude session history into a dashboard, classifies you as a D&D-style character based on how you actually use AI, and gives you a share card to brag about it.

<p align="center">
  <img src="docs/hero-arcane-augur.png" width="240" alt="The Arcane Augur — sample card" />
  <img src="docs/hero-mad-inventor.png" width="240" alt="The Mad Inventor — sample card" />
  <img src="docs/hero-pathfinder.png" width="240" alt="The Pathfinder — sample card" />
</p>

## What it does

Type `/nimbus_fly` in any Cowork chat and you get:

- **Workstreams** — your sessions bucketed by category (content production, communications, analytics, planning, marketing, tooling, code, etc.) so you can see where AI time actually goes.
- **Recommended actions** — a ranked list of specific things to audit, fix, or close: the heaviest scheduled tasks, abandoned heavy threads, workflows failing most often. Action buttons hand the work to your chat agent which executes via Cowork's `scheduled-tasks` MCP.
- **A class card** — Nimbus scores you against 12 Jungian-inspired archetypes (Conjurer, Oracle, Maker, Strategist, Steward, Cartographer, Fixer, Connector, Wildcard, Generalist, Maverick, Newcomer), picks your top two, and maps the pair to one of **132 hand-written D&D-style fusion classes** with a trait line. You also get a level (Nimbus Curious → Cadet → Captain → Champion → Conjurer) based on volume.
- **A share card** — a 1080×1350 Instagram/LinkedIn-ready image with a neon gradient background, custom icon for your archetype, ceremonial copy, and the Nimbus wordmark. Export as SVG (always works) or PNG (via resvg-py).
- **Tool, MCP, and skill breakdowns** — see what Claude actually does on your behalf across every session.
- **Daily and weekly activity charts** — when you're most active.

## How it works (architecture)

Nimbus ships a **bundled Python MCP server**. Cowork launches it as a native process on plugin install, so it has full filesystem access — it can read your `local-agent-mode-sessions` folder directly, no sandbox limitations. The chat-agent skill calls the MCP server's tools, gets back a self-contained HTML dashboard, and drops it into a Cowork artifact.

This avoids every limitation you hit trying to do this from inside chat: no `pip install` step on each refresh, no terminal running, no sandbox path issues.

## Install

1. `pip install -r requirements.txt` (one-time).
2. Drag `nimbus.zip` into Cowork's plugin manager.
3. Accept.

## Usage

In any chat:

```
/nimbus_fly
```

The plugin walks every session it can see, parses transcripts, computes analytics, and opens the dashboard as a Cowork artifact in your sidebar.

To **share your class**, click **Share my card** on the hero card. The modal opens with the SVG preview and two export buttons:

- **Download SVG** — instant, works everywhere. Open the file in any browser, drag into any social platform.
- **Save PNG (via coach)** — sends a `Coach action: save my Nimbus card as PNG` prompt to chat. The coach calls the bundled MCP tool, which renders a 1080×1350 PNG via resvg-py and saves it to your Documents folder.

To act on findings (disable a scheduled task, audit a prompt, summarise a session), click the relevant button on the dashboard. The modal copies a structured prompt to your clipboard. Paste it into chat. The coach executes the action via the appropriate MCP after a confirmation step.

## Requirements

- **Python 3.10+** on `PATH`. The bundled MCP server is Python.
- **`mcp`** — the official Python MCP SDK. Listed in `requirements.txt`.
- **`resvg-py`** — for PNG export. Pre-built wheels for Windows, macOS, and Linux on PyPI, no system dependencies. Listed in `requirements.txt`.

No telemetry. No network calls outside Cowork's own MCP protocol. The MCP server reads your local files only.

## Configuration

Everything lives in `server/workstreams.yaml`.

**Your name on the share card.** Nimbus auto-detects from your OS account (e.g. a Windows user named "Adwait Nautiyal" becomes "Adwait" on the card). If auto-detect picks something junky, or you want to use a nickname, set it explicitly at the top of the yaml:

```yaml
display_name: "Adwait"
```

Leave it blank to fall through to auto-detect. If both fail, the card reads "Adventurer" and the dashboard tells you where to set it.

**Workstream categories.** The defaults are intentionally generic (content production, communications, social media, marketing campaigns, analytics, planning, research, tooling, code, documentation, hiring). Edit the file to add buckets relevant to your work — first matching rule wins.

```yaml
workstreams:
  - label: "My team's standups"
    keywords: ["standup", "weekly-status", "team-update"]
```

Re-run `/nimbus_fly` to apply.

## The 12 archetypes and 5 levels

| Archetype     | D&D class           | What scores high                                       |
|---------------|---------------------|--------------------------------------------------------|
| Conjurer      | Wizard              | Sub-agent spawns, scheduled tasks, browser automation  |
| Oracle        | Cleric (Knowledge)  | Read-heavy, WebSearch, research workflows              |
| Maker         | Artificer           | Output files (docx, pptx, code), shipping              |
| Strategist    | Paladin             | Planning skills, audits, weekly/monthly retros         |
| Steward      