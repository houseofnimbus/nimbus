"""
Cowork Coach classification — archetype scoring, level computation, fusion classes.

Given an aggregated view of a user's session history, returns:
- Their level (Cowork Curious → Cowork Conjurer, volume-driven)
- Their primary and secondary archetype (top 2 scores)
- Their fusion class name + one-line trait

All 132 ordered archetype pairs have a bespoke fusion class. No template fallback.
"""

from __future__ import annotations

import getpass
import os
import re
from collections import Counter
from typing import Dict, List, Tuple


def _detect_user_name() -> str:
    """Best-effort guess at the user's first name from the OS account.

    Strips trailing digits, splits on dots/underscores/hyphens, returns the first
    word title-cased. Returns "" if nothing usable is found, so callers can fall
    back to a generic default.
    """
    raw = ""
    try:
        raw = getpass.getuser() or ""
    except Exception:
        raw = ""
    if not raw:
        raw = os.environ.get("USERNAME", "") or os.environ.get("USER", "")
    if not raw:
        return ""
    cleaned = re.sub(r"\d+$", "", raw)
    parts = [p for p in re.split(r"[._\-\s]+", cleaned) if p]
    if not parts:
        return ""
    return parts[0].title()


# ---------------------------------------------------------------------------
# Archetype definitions
# ---------------------------------------------------------------------------

ARCHETYPES = [
    "Conjurer", "Oracle", "Maker", "Strategist", "Steward", "Cartographer",
    "Fixer", "Connector", "Wildcard", "Generalist", "Maverick", "Newcomer",
]

ARCHETYPE_TO_DND_CLASS = {
    "Conjurer": "Wizard",
    "Oracle": "Cleric (Knowledge)",
    "Maker": "Artificer",
    "Strategist": "Paladin",
    "Steward": "Cleric (Life)",
    "Cartographer": "Ranger",
    "Fixer": "Fighter",
    "Connector": "Bard",
    "Wildcard": "Sorcerer",
    "Generalist": "Monk",
    "Maverick": "Rogue",
    "Newcomer": "Commoner",
}

ARCHETYPE_TAGLINE = {
    "Conjurer":     "Summons agents and schedules. The work runs itself.",
    "Oracle":       "Reads, researches, divines patterns from the noise.",
    "Maker":        "Ships files. Docs, decks, code, designs leave the building.",
    "Strategist":   "Plans rhythms, runs audits, keeps the team on course.",
    "Steward":      "Drafts on behalf of others. Comms, outreach, replies.",
    "Cartographer": "Tries every tool, every MCP, every skill at least once.",
    "Fixer":        "Edit, run, debug, ship. Make-it-work loop.",
    "Connector":    "Builds relationships at scale. Networks are the work.",
    "Wildcard":     "Eclectic, unpredictable, raw. Power without pattern.",
    "Generalist":   "Balanced across everything. No single specialty dominates.",
    "Maverick":     "Off-piste workflows. Rare MCPs, edge cases.",
    "Newcomer":     "Fresh. Still finding the shape of how to work with this.",
}

# ---------------------------------------------------------------------------
# Level thresholds (sessions, tokens — higher of the two qualifies)
# ---------------------------------------------------------------------------

LEVELS = [
    # (name, min_sessions, min_tokens, description)
    ("Nimbus Curious",   0,   0,        "Just getting started. Every chat is a new spell."),
    ("Nimbus Cadet",     10,  100_000,  "Past first contact. Patterns are forming."),
    ("Nimbus Captain",   50,  500_000,  "Real habit. Cowork shows up in your week."),
    ("Nimbus Champion",  200, 2_000_000, "Heavy reliance. The tool is part of the team."),
    ("Nimbus Conjurer",  500, 5_000_000, "Mastery tier. AI runs alongside everything."),
]


def compute_level(total_sessions: int, total_tokens: int) -> Tuple[str, str]:
    """Return (level name, level description) based on the highest tier the user qualifies for."""
    qualifying = LEVELS[0]
    for tier in LEVELS:
        name, min_s, min_t, _ = tier
        if total_sessions >= min_s or total_tokens >= min_t:
            qualifying = tier
    return qualifying[0], qualifying[3]


# ---------------------------------------------------------------------------
# Archetype scoring
# ---------------------------------------------------------------------------

def _safe(counter, key):
    try:
        return counter.get(key, 0)
    except Exception:
        return 0


def score_archetypes(profile: Dict) -> Dict[str, float]:
    """
    Compute a score for each archetype from a user profile dict.

    Expected profile keys (aggregated across all sessions):
      total_sessions, total_messages, total_tokens, total_tool_calls,
      total_outputs, total_subagents, total_errors,
      tool_breakdown (Counter), mcp_breakdown (Counter),
      skill_breakdown (Counter), output_type_breakdown (Counter),
      session_titles (list[str]) — for keyword counting,
      scheduled_session_count (int)
    """
    tool = profile.get("tool_breakdown", Counter())
    mcp = profile.get("mcp_breakdown", Counter())
    skill = profile.get("skill_breakdown", Counter())
    outputs = profile.get("output_type_breakdown", Counter())
    titles = profile.get("session_titles", [])
    total_sessions = profile.get("total_sessions", 0)
    total_tokens = profile.get("total_tokens", 0)
    total_outputs = profile.get("total_outputs", 0)
    total_subagents = profile.get("total_subagents", 0)
    scheduled = profile.get("scheduled_session_count", 0)

    # Helper: count titles containing any of the keywords
    def title_has(*kws):
        kws = [k.lower() for k in kws]
        return sum(1 for t in titles if any(k in (t or "").lower() for k in kws))

    # Distinct counts
    distinct_mcps = len([k for k, v in mcp.items() if v > 0])
    distinct_skills = len([k for k, v in skill.items() if v > 0])
    distinct_tools = len([k for k, v in tool.items() if v > 0])

    # Tool category sums
    edits = _safe(tool, "Edit") + _safe(tool, "Write") + _safe(tool, "NotebookEdit")
    reads = _safe(tool, "Read")
    bashes = _safe(tool, "mcp__workspace__bash") + _safe(tool, "Bash")
    websearches = _safe(tool, "WebSearch") + _safe(tool, "mcp__workspace__web_fetch")

    # Browser activity (Claude in Chrome MCP)
    browser_calls = _safe(mcp, "Claude in Chrome") + _safe(mcp, "Claude_in_Chrome")

    scores = {}

    scores["Conjurer"] = (
        total_subagents * 5
        + scheduled * 2
        + (browser_calls // 100)
    )
    scores["Oracle"] = (
        reads * 0.4
        + websearches * 3
        + title_has("research", "investigate", "look at", "analyse", "audit") * 2
    )
    scores["Maker"] = (
        total_outputs * 4
        + (_safe(outputs, "docx") + _safe(outputs, "pptx") + _safe(outputs, "pdf")) * 3
        + (_safe(outputs, "png") + _safe(outputs, "jpg") + _safe(outputs, "svg")) * 2
        + title_has("draft", "write", "create", "build a") * 1
    )
    scores["Strategist"] = (
        title_has("plan", "strategy", "audit", "review", "retro", "kickoff", "sweep") * 4
        + _safe(skill, "red-health-social-planner:plan-week") * 8
        + _safe(skill, "anthropic-skills:working-rules") * 5
    )
    scores["Steward"] = (
        title_has("draft", "outreach", "reply", "email", "respond") * 2
        + title_has("digest", "summary", "wrap") * 2
        + _safe(skill, "red-health-marketing:sound-human") * 4
    )
    scores["Cartographer"] = (
        distinct_mcps * 6
        + distinct_skills * 4
        + distinct_tools * 1
    )
    scores["Fixer"] = (
        edits * 1.5
        + bashes * 0.8
        + title_has("fix", "debug", "broken", "error") * 3
    )
    scores["Connector"] = (
        title_has("linkedin", "twitter", "instagram", "post", "comment", "dm") * 2
        + _safe(skill, "anthropic-skills:instagram-captions") * 4
        + (browser_calls // 200)
    )
    # Wildcard: high variance — one or two outsized categories
    if total_sessions > 5:
        # Rough variance proxy: max score so far minus mean
        non_wild_scores = [v for k, v in scores.items() if k != "Wildcard"]
        if non_wild_scores:
            top = max(non_wild_scores)
            mean = sum(non_wild_scores) / max(1, len(non_wild_scores))
            scores["Wildcard"] = max(0, (top - mean) * 0.3)
        else:
            scores["Wildcard"] = 0
    else:
        scores["Wildcard"] = 0
    # Generalist: low variance, broad coverage
    if total_sessions > 10:
        non_gen_scores = [v for k, v in scores.items() if k not in ("Generalist", "Wildcard")]
        if non_gen_scores:
            top = max(non_gen_scores) or 1
            mean = sum(non_gen_scores) / max(1, len(non_gen_scores))
            spread = max(1.0, top - mean)
            scores["Generalist"] = (mean / spread) * 4
        else:
            scores["Generalist"] = 0
    else:
        scores["Generalist"] = 0
    # Maverick: rare MCPs (those appearing infrequently get bonus)
    rare_mcp_calls = sum(v for v in mcp.values() if 0 < v < 10)
    scores["Maverick"] = (
        rare_mcp_calls * 1.5
        + title_has("naukri", "iimjobs", "stitch") * 2
    )
    scores["Newcomer"] = max(0, 30 - total_sessions) * 2

    return scores


def top_two_archetypes(scores: Dict[str, float]) -> Tuple[str, str]:
    """Return (primary, secondary) — the two highest-scoring archetypes."""
    sorted_arche = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    if not sorted_arche:
        return ("Newcomer", "Generalist")
    primary = sorted_arche[0][0]
    secondary = "Generalist"
    for name, _ in sorted_arche[1:]:
        if name != primary:
            secondary = name
            break
    return primary, secondary


# ---------------------------------------------------------------------------
# Fusion classes — all 132 ordered pairs, hand-written
# ---------------------------------------------------------------------------

# Format: (primary, secondary) -> (class_name, trait_line)

FUSION = {}

# --- Conjurer primary ---
FUSION[("Conjurer", "Oracle")]      = ("The Arcane Augur",     "Wizard-Cleric. Reads the pattern, then makes it real.")
FUSION[("Conjurer", "Maker")]       = ("The Forgemage",        "Wizard-Artificer. Builds engines that cast their own spells.")
FUSION[("Conjurer", "Strategist")]  = ("The Archmage",         "Wizard-Paladin. Disciplined power, deployed on schedule.")
FUSION[("Conjurer", "Steward")]     = ("The Patron Mage",      "Wizard-Cleric. Channels arcane labour on the team's behalf.")
FUSION[("Conjurer", "Cartographer")] = ("The Planeswalker",    "Wizard-Ranger. Maps unseen realms, summons what they find.")
FUSION[("Conjurer", "Fixer")]       = ("The Battle Mage",      "Wizard-Fighter. Spells when there's time. Hammer when there isn't.")
FUSION[("Conjurer", "Connector")]   = ("The Court Mage",       "Wizard-Bard. Weaves enchantments through people, not parchment.")
FUSION[("Conjurer", "Wildcard")]    = ("The Chaos Mage",       "Wizard-Sorcerer. Spells with a side of unintended consequences.")
FUSION[("Conjurer", "Generalist")]  = ("The Eclectic Mage",    "Wizard-Monk. No school dominates, but every school is studied.")
FUSION[("Conjurer", "Maverick")]    = ("The Hedge Wizard",     "Wizard-Rogue. Learned in back alleys, casts what isn't licensed.")
FUSION[("Conjurer", "Newcomer")]    = ("The Apprentice Mage",  "Wizard-Commoner. Power is still growing into the staff.")

# --- Oracle primary ---
FUSION[("Oracle", "Conjurer")]      = ("The Diviner",          "Cleric-Wizard. Sees the future, then summons what it asks for.")
FUSION[("Oracle", "Maker")]         = ("The Lore-Smith",       "Cleric-Artificer. Crafts artefacts of accumulated wisdom.")
FUSION[("Oracle", "Strategist")]    = ("The Loremaster",       "Cleric-Paladin. Wisdom as authority. Reads first, commands second.")
FUSION[("Oracle", "Steward")]       = ("The Hermit Priest",    "Cleric-Cleric. Quiet sage tending a small congregation.")
FUSION[("Oracle", "Cartographer")]  = ("The Wandering Sage",   "Cleric-Ranger. Collects knowledge across roads others forget.")
FUSION[("Oracle", "Fixer")]         = ("The Knight Errant",    "Cleric-Fighter. Knowledge in one hand, mace in the other.")
FUSION[("Oracle", "Connector")]     = ("The Skald",            "Cleric-Bard. Storyteller of deep truths; people listen.")
FUSION[("Oracle", "Wildcard")]      = ("The Mad Seer",         "Cleric-Sorcerer. Visions arrive sideways but always arrive.")
FUSION[("Oracle", "Generalist")]    = ("The Contemplative",    "Cleric-Monk. Quiet study across many disciplines at once.")
FUSION[("Oracle", "Maverick")]      = ("The Forbidden Scribe", "Cleric-Rogue. Reads the texts that weren't meant to be read.")
FUSION[("Oracle", "Newcomer")]      = ("The Acolyte",          "Cleric-Commoner. Studying, gathering, not yet certain.")

# --- Maker primary ---
FUSION[("Maker", "Conjurer")]       = ("The Animator",         "Artificer-Wizard. Builds things that move themselves.")
FUSION[("Maker", "Oracle")]         = ("The Visionary Artisan","Artificer-Cleric. Crafts what others hadn't known they needed.")
FUSION[("Maker", "Strategist")]     = ("The Architect",        "Artificer-Paladin. Designs, plans, ships. Buildings stand.")
FUSION[("Maker", "Steward")]        = ("The Quartermaster",    "Artificer-Cleric. Builds tools for whoever needs them most.")
FUSION[("Maker", "Cartographer")]   = ("The Worldsmith",       "Artificer-Ranger. Builds new worlds, then maps them.")
FUSION[("Maker", "Fixer")]          = ("The Engineer",         "Artificer-Fighter. Builds, breaks, repairs, ships, repeat.")
FUSION[("Maker", "Connector")]      = ("The Showman",          "Artificer-Bard. Builds spectacle. The crowd gathers.")
FUSION[("Maker", "Wildcard")]       = ("The Mad Inventor",     "Artificer-Sorcerer. Builds impossible things that somehow work.")
FUSION[("Maker", "Generalist")]     = ("The Tinkerer",         "Artificer-Monk. Always making, never the same thing twice.")
FUSION[("Maker", "Maverick")]       = ("The Underground Smith","Artificer-Rogue. Crafts what the guild won't sanction.")
FUSION[("Maker", "Newcomer")]       = ("The Apprentice Smith", "Artificer-Commoner. First sparks, learning the hammer.")

# --- Strategist primary ---
FUSION[("Strategist", "Conjurer")]      = ("The Tactician Mage",   "Paladin-Wizard. Plans the campaign, summons the army.")
FUSION[("Strategist", "Oracle")]        = ("The Sage Commander",   "Paladin-Cleric. Plans informed by deeper knowledge.")
FUSION[("Strategist", "Maker")]         = ("The Field Architect",  "Paladin-Artificer. Plans become buildings, fast.")
FUSION[("Strategist", "Steward")]       = ("The Steward Knight",   "Paladin-Cleric. Disciplined service to the team.")
FUSION[("Strategist", "Cartographer")]  = ("The Vanguard",         "Paladin-Ranger. Plans the route, walks point.")
FUSION[("Strategist", "Fixer")]         = ("The Warlord",          "Paladin-Fighter. Wars planned, fought, won. Front-led.")
FUSION[("Strategist", "Connector")]     = ("The Diplomat",         "Paladin-Bard. Relationships run like campaigns.")
FUSION[("Strategist", "Wildcard")]      = ("The Reckless Captain", "Paladin-Sorcerer. Plans by gambit. The gambits land.")
FUSION[("Strategist", "Generalist")]    = ("The Marshal",          "Paladin-Monk. Disciplined, balanced, leads from the front.")
FUSION[("Strategist", "Maverick")]      = ("The Insurgent",        "Paladin-Rogue. Plans the overthrow with patience.")
FUSION[("Strategist", "Newcomer")]      = ("The Young Officer",    "Paladin-Commoner. Fresh eyes plan with unexpected clarity.")

# --- Steward primary ---
FUSION[("Steward", "Conjurer")]      = ("The Patron Cleric",    "Cleric-Wizard. Channels arcane labour for the team's sake.")
FUSION[("Steward", "Oracle")]        = ("The Confessor",        "Cleric-Cleric. Knows what people need before they ask.")
FUSION[("Steward", "Maker")]         = ("The Almoner",          "Cleric-Artificer. Crafts gifts and tools for the community.")
FUSION[("Steward", "Strategist")]    = ("The Steward Marshal",  "Cleric-Paladin. Service rendered with structure.")
FUSION[("Steward", "Cartographer")]  = ("The Pilgrim Priest",   "Cleric-Ranger. Tends communities along distant roads.")
FUSION[("Steward", "Fixer")]         = ("The War Cleric",       "Cleric-Fighter. Fights for those who cannot.")
FUSION[("Steward", "Connector")]     = ("The Herald",           "Cleric-Bard. Speaks for others. Carries the message.")
FUSION[("Steward", "Wildcard")]      = ("The Mystic Healer",    "Cleric-Sorcerer. Healing arrives by unusual paths.")
FUSION[("Steward", "Generalist")]    = ("The Parish Cleric",    "Cleric-Monk. Quietly handles whatever's needed.")
FUSION[("Steward", "Maverick")]      = ("The Renegade Cleric",  "Cleric-Rogue. Tends to those the order forgot.")
FUSION[("Steward", "Newcomer")]      = ("The Novice",           "Cleric-Commoner. Joined the order. Learning to serve.")

# --- Cartographer primary ---
FUSION[("Cartographer", "Conjurer")]   = ("The Astral Ranger",    "Ranger-Wizard. Maps planes others can't reach.")
FUSION[("Cartographer", "Oracle")]     = ("The Lore Hunter",      "Ranger-Cleric. Tracks knowledge through wilderness.")
FUSION[("Cartographer", "Maker")]      = ("The Frontier Artificer","Ranger-Artificer. Builds in places nobody else sets up camp.")
FUSION[("Cartographer", "Strategist")] = ("The Vanguard Scout",   "Ranger-Paladin. Plans by walking ahead.")
FUSION[("Cartographer", "Steward")]    = ("The Wayfarer Priest",  "Ranger-Cleric. Cares for travellers. Knows the roads.")
FUSION[("Cartographer", "Fixer")]      = ("The Trailblazer",      "Ranger-Fighter. Forces a path through resistance.")
FUSION[("Cartographer", "Connector")]  = ("The Pathfinder",       "Ranger-Bard. Maps networks of people.")
FUSION[("Cartographer", "Wildcard")]   = ("The Beastmaster",      "Ranger-Sorcerer. Wild, untamed, follows instincts.")
FUSION[("Cartographer", "Generalist")] = ("The Wanderer",         "Ranger-Monk. Goes everywhere, masters nothing in particular.")
FUSION[("Cartographer", "Maverick")]   = ("The Rogue Scout",      "Ranger-Rogue. Explores the territory forbidden to others.")
FUSION[("Cartographer", "Newcomer")]   = ("The Wide-Eyed Wanderer","Ranger-Commoner. Everything is new and worth seeing.")

# --- Fixer primary ---
FUSION[("Fixer", "Conjurer")]      = ("The Spellsword",      "Fighter-Wizard. Force first, focus second. Both work.")
FUSION[("Fixer", "Oracle")]        = ("The Battle Cleric",   "Fighter-Cleric. Wisdom-informed, applied with iron.")
FUSION[("Fixer", "Maker")]         = ("The Battle Engineer", "Fighter-Artificer. Builds repairs mid-fight.")
FUSION[("Fixer", "Strategist")]    = ("The Captain",         "Fighter-Paladin. Fights at the front, plans from the front.")
FUSION[("Fixer", "Steward")]       = ("The Protector",       "Fighter-Cleric. Stands between trouble and the team.")
FUSION[("Fixer", "Cartographer")]  = ("The Pathblade",       "Fighter-Ranger. Cuts new routes through resistance.")
FUSION[("Fixer", "Connector")]     = ("The Champion",        "Fighter-Bard. Fights for the cause others rally to.")
FUSION[("Fixer", "Wildcard")]      = ("The Berserker",       "Fighter-Sorcerer. Force without finesse. Effective.")
FUSION[("Fixer", "Generalist")]    = ("The Soldier",         "Fighter-Monk. Reliable, capable, no flourish.")
FUSION[("Fixer", "Maverick")]      = ("The Saboteur",        "Fighter-Rogue. Breaks the broken systems on purpose.")
FUSION[("Fixer", "Newcomer")]      = ("The Eager Recruit",   "Fighter-Commoner. New to the front, throws themselves at the work.")

# --- Connector primary ---
FUSION[("Connector", "Conjurer")]     = ("The Charm Mage",        "Bard-Wizard. Spellbinding charisma, literally.")
FUSION[("Connector", "Oracle")]       = ("The Sage Bard",         "Bard-Cleric. Storyteller of deeper truths.")
FUSION[("Connector", "Maker")]        = ("The Showman-Smith",     "Bard-Artificer. Builds spectacle. Knows the crowd.")
FUSION[("Connector", "Strategist")]   = ("The Statesman",         "Bard-Paladin. Networks deployed strategically.")
FUSION[("Connector", "Steward")]      = ("The Envoy",             "Bard-Cleric. Pure diplomacy. Carries everyone's message.")
FUSION[("Connector", "Cartographer")] = ("The Travelling Bard",   "Bard-Ranger. Sings in every tavern from coast to coast.")
FUSION[("Connector", "Fixer")]        = ("The Champion-Bard",     "Bard-Fighter. Fights, then writes the song about it.")
FUSION[("Connector", "Wildcard")]     = ("The Trickster Bard",    "Bard-Sorcerer. Performances that go anywhere.")
FUSION[("Connector", "Generalist")]   = ("The Court Bard",        "Bard-Monk. Balanced wit. Every audience served.")
FUSION[("Connector", "Maverick")]     = ("The Rebel Poet",        "Bard-Rogue. Songs the court doesn't want sung.")
FUSION[("Connector", "Newcomer")]     = ("The Busker",            "Bard-Commoner. Just starting. Finding their voice.")

# --- Wildcard primary ---
FUSION[("Wildcard", "Conjurer")]      = ("The Wild Mage",          "Sorcerer-Wizard. Power without study. Spells go sideways.")
FUSION[("Wildcard", "Oracle")]        = ("The Storm Seer",         "Sorcerer-Cleric. Visions in flashes; usually right.")
FUSION[("Wildcard", "Maker")]         = ("The Mad Inventor",       "Sorcerer-Artificer. Builds weird things that work anyway.")
FUSION[("Wildcard", "Strategist")]    = ("The Gambit Captain",     "Sorcerer-Paladin. Plans by gambit; the gambits land.")
FUSION[("Wildcard", "Steward")]       = ("The Chaos Cleric",       "Sorcerer-Cleric. Faith with a wild streak.")
FUSION[("Wildcard", "Cartographer")]  = ("The Storm Ranger",       "Sorcerer-Ranger. Goes where the wind takes them.")
FUSION[("Wildcard", "Fixer")]         = ("The Stormblade",         "Sorcerer-Fighter. Fights with elemental fury.")
FUSION[("Wildcard", "Connector")]     = ("The Festival Trickster", "Sorcerer-Bard. The party only happens when they arrive.")
FUSION[("Wildcard", "Generalist")]    = ("The Drifter",            "Sorcerer-Monk. Carries everything, commits to nothing.")
FUSION[("Wildcard", "Maverick")]      = ("The Outlaw Sorcerer",    "Sorcerer-Rogue. Power, no rules, no apology.")
FUSION[("Wildcard", "Newcomer")]      = ("The Sparking Novice",    "Sorcerer-Commoner. Raw potential. Hasn't found focus.")

# --- Generalist primary ---
FUSION[("Generalist", "Conjurer")]      = ("The Mystic Monk",         "Monk-Wizard. Discipline with arcane edges.")
FUSION[("Generalist", "Oracle")]        = ("The Loremonk",            "Monk-Cleric. Quiet study, wide curiosity.")
FUSION[("Generalist", "Maker")]         = ("The Craftsman Monk",      "Monk-Artificer. Disciplined practice across many crafts.")
FUSION[("Generalist", "Strategist")]    = ("The Disciplined Hand",    "Monk-Paladin. Balance executed with intent.")
FUSION[("Generalist", "Steward")]       = ("The Servant Monk",        "Monk-Cleric. Quietly handles whatever's needed.")
FUSION[("Generalist", "Cartographer")]  = ("The Wandering Monk",      "Monk-Ranger. Travels light, learns from every road.")
FUSION[("Generalist", "Fixer")]         = ("The Iron Hand",           "Monk-Fighter. Reliable strike. No flourish.")
FUSION[("Generalist", "Connector")]     = ("The Diplomat Monk",       "Monk-Bard. Balance in every conversation.")
FUSION[("Generalist", "Wildcard")]      = ("The Wandering Spark",     "Monk-Sorcerer. Disciplined chaos.")
FUSION[("Generalist", "Maverick")]      = ("The Hermit",              "Monk-Rogue. Rejects the order. Keeps the practice.")
FUSION[("Generalist", "Newcomer")]      = ("The Initiate",            "Monk-Commoner. Starting the long road.")

# --- Maverick primary ---
FUSION[("Maverick", "Conjurer")]      = ("The Arcane Trickster",   "Rogue-Wizard. Sneaks past the establishment with spells.")
FUSION[("Maverick", "Oracle")]        = ("The Heretic Scholar",    "Rogue-Cleric. Reads what isn't supposed to be read.")
FUSION[("Maverick", "Maker")]         = ("The Rogue Artificer",    "Rogue-Artificer. Builds what the rules forbid.")
FUSION[("Maverick", "Strategist")]    = ("The Rebel Captain",      "Rogue-Paladin. Plans against the established order.")
FUSION[("Maverick", "Steward")]       = ("The Outlaw Priest",      "Rogue-Cleric. Tends to those the system forgot.")
FUSION[("Maverick", "Cartographer")]  = ("The Smuggler",           "Rogue-Ranger. Knows routes nobody else uses.")
FUSION[("Maverick", "Fixer")]         = ("The Mercenary",          "Rogue-Fighter. Fights for the right reason this time.")
FUSION[("Maverick", "Connector")]     = ("The Spy",                "Rogue-Bard. Networks, but underground.")
FUSION[("Maverick", "Wildcard")]      = ("The Mad Outlaw",         "Rogue-Sorcerer. Chaos and conviction in equal measure.")
FUSION[("Maverick", "Generalist")]    = ("The Drifter Rogue",      "Rogue-Monk. At home nowhere, comfortable everywhere.")
FUSION[("Maverick", "Newcomer")]      = ("The Streetkid",          "Rogue-Commoner. Learning by doing the wrong things first.")

# --- Newcomer primary ---
FUSION[("Newcomer", "Conjurer")]      = ("The Hedgemage",            "Commoner-Wizard. Picked up a few tricks. Learning fast.")
FUSION[("Newcomer", "Oracle")]        = ("The Curious Acolyte",      "Commoner-Cleric. Reading everything. Retaining most of it.")
FUSION[("Newcomer", "Maker")]         = ("The Tinkering Apprentice", "Commoner-Artificer. Building first things. Hammer in hand.")
FUSION[("Newcomer", "Strategist")]    = ("The Squire",               "Commoner-Paladin. Apprenticing. Learning the disciplines.")
FUSION[("Newcomer", "Steward")]       = ("The Helper",               "Commoner-Cleric. Wants to be useful. Figuring out how.")
FUSION[("Newcomer", "Cartographer")]  = ("The Pilgrim",              "Commoner-Ranger. Walking. Every horizon is new.")
FUSION[("Newcomer", "Fixer")]         = ("The Eager Hand",           "Commoner-Fighter. Throws themselves at the work.")
FUSION[("Newcomer", "Connector")]     = ("The Friendly Newcomer",    "Commoner-Bard. Already making friends with everyone.")
FUSION[("Newcomer", "Wildcard")]      = ("The Lucky One",            "Commoner-Sorcerer. Things keep working out unexpectedly.")
FUSION[("Newcomer", "Generalist")]    = ("The Open Student",         "Commoner-Monk. Curious about everything.")
FUSION[("Newcomer", "Maverick")]      = ("The Restless One",         "Commoner-Rogue. New, but already questioning everything.")


def get_fusion_class(primary: str, secondary: str) -> Tuple[str, str]:
    """Return (class_name, trait_line) for the dual archetype pair."""
    return FUSION.get((primary, secondary), (f"The {primary}-{secondary}", f"{primary} primary with {secondary} aspects."))


# ---------------------------------------------------------------------------
# Top-level classify entry point
# ---------------------------------------------------------------------------

def classify(profile: Dict) -> Dict:
    """
    Given an aggregated profile, return the user's classification.

    Returns:
      {
        "level": "Nimbus Champion",
        "level_description": "...",
        "primary": "Conjurer",
        "primary_tagline": "...",
        "secondary": "Oracle",
        "secondary_tagline": "...",
        "class_name": "The Arcane Augur",
        "class_trait": "...",
        "primary_dnd": "Wizard",
        "secondary_dnd": "Cleric (Knowledge)",
        "scores": {<all 12 archetype scores>},
      }
    """
    level_name, level_desc = compute_level(
        profile.get("total_sessions", 0),
        profile.get("total_tokens", 0),
    )
    scores = score_archetypes(profile)
    primary, secondary = top_two_archetypes(scores)
    class_name, class_trait = get_fusion_class(primary, secondary)
    return {
        "level": level_name,
        "level_description": level_desc,
        "primary": primary,
        "primary_tagline": ARCHETYPE_TAGLINE.get(primary, ""),
        "secondary": secondary,
        "secondary_tagline": ARCHETYPE_TAGLINE.get(secondary, ""),
        "class_name": class_name,
        "class_trait": class_trait,
        "primary_dnd": ARCHETYPE_TO_DND_CLASS.get(primary, ""),
        "secondary_dnd": ARCHETYPE_TO_DND_CLASS.get(secondary, ""),
        "scores": scores,
    }


# ---------------------------------------------------------------------------
# Share card — Strava-inspired SVG
# ---------------------------------------------------------------------------



NEON_PALETTE = {
    "Conjurer":     "#B400FF",  # electric purple — arcane, mystical
    "Oracle":       "#00E5FF",  # cyan — clarity, divination
    "Maker":        "#C8FF00",  # lime — Strava classic, the maker's colour
    "Strategist":   "#FFD600",  # gold — leadership, regal
    "Steward":      "#00E676",  # mint — care, growth
    "Cartographer": "#1DE9B6",  # turquoise — wilderness, exploration
    "Fixer":        "#FF6D00",  # orange — action, alert
    "Connector":    "#FF1493",  # hot pink — warm, social
    "Wildcard":     "#FF00E0",  # magenta — raw, vibrant
    "Generalist":   "#40C4FF",  # sky blue — balanced, open
    "Maverick":     "#76FF03",  # acid green — sharp, outsider
    "Newcomer":     "#FF8A65",  # coral — soft, beginning
}

NEON_GRADIENT = {
    "Conjurer":     ("#D580FF", "#6A0DAD"),  # bright violet -> deep purple
    "Oracle":       ("#00E5FF", "#0277BD"),  # cyan -> sapphire
    "Maker":        ("#DCFF33", "#558B2F"),  # bright lime -> deep green
    "Strategist":   ("#FFE066", "#E65100"),  # gold -> burnt orange
    "Steward":      ("#69F0AE", "#00897B"),  # mint -> deep teal
    "Cartographer": ("#5CFBE0", "#00695C"),  # turquoise -> deep teal-green
    "Fixer":        ("#FFAB40", "#BF360C"),  # warm orange -> burnt red
    "Connector":    ("#FF80AB", "#AD1457"),  # blush pink -> deep rose
    "Wildcard":     ("#FF66E0", "#6A1B9A"),  # magenta -> royal purple
    "Generalist":   ("#80D8FF", "#0D47A1"),  # sky -> deep blue
    "Maverick":     ("#CCFF90", "#558B2F"),  # acid green -> deep forest
    "Newcomer":     ("#FFCCBC", "#D84315"),  # peach -> terra cotta red
}


ICON_SVG = {
    "Conjurer": (
        '<g stroke="currentColor" fill="none" stroke-width="8" stroke-linecap="round">'
        '<circle cx="100" cy="100" r="14" fill="currentColor" stroke="none"/>'
        '<line x1="100" y1="20" x2="100" y2="50"/>'
        '<line x1="100" y1="150" x2="100" y2="180"/>'
        '<line x1="20" y1="100" x2="50" y2="100"/>'
        '<line x1="150" y1="100" x2="180" y2="100"/>'
        '<line x1="43" y1="43" x2="64" y2="64"/>'
        '<line x1="136" y1="136" x2="157" y2="157"/>'
        '<line x1="43" y1="157" x2="64" y2="136"/>'
        '<line x1="136" y1="64" x2="157" y2="43"/>'
        '</g>'
    ),
    "Oracle": (
        '<g stroke="currentColor" fill="none" stroke-width="8" stroke-linejoin="round" stroke-linecap="round">'
        '<path d="M30 100 Q100 40 170 100 Q100 160 30 100 Z"/>'
        '<circle cx="100" cy="100" r="22"/>'
        '<circle cx="100" cy="100" r="9" fill="currentColor" stroke="none"/>'
        '</g>'
    ),
    "Maker": (
        '<g stroke="currentColor" fill="none" stroke-width="8" stroke-linejoin="round">'
        '<path d="M100 25 L165 90 L100 175 L35 90 Z"/>'
        '<path d="M70 75 L100 25 L130 75"/>'
        '<line x1="70" y1="75" x2="130" y2="75"/>'
        '<line x1="70" y1="75" x2="100" y2="175"/>'
        '<line x1="130" y1="75" x2="100" y2="175"/>'
        '</g>'
    ),
    "Strategist": (
        '<g stroke="currentColor" fill="none" stroke-width="8" stroke-linejoin="round" stroke-linecap="round">'
        '<path d="M40 35 L40 165 L100 140 L160 165 L160 35 Z"/>'
        '<line x1="55" y1="60" x2="80" y2="60"/>'
        '<line x1="55" y1="85" x2="100" y2="85"/>'
        '<line x1="55" y1="110" x2="80" y2="110"/>'
        '</g>'
    ),
    "Steward": (
        '<g stroke="currentColor" fill="none" stroke-width="8" stroke-linejoin="round" stroke-linecap="round">'
        '<path d="M100 175 Q30 130 30 80 Q30 40 65 40 Q85 40 100 65 Q115 40 135 40 Q170 40 170 80 Q170 130 100 175 Z"/>'
        '<line x1="60" y1="80" x2="80" y2="105"/>'
        '<line x1="80" y1="80" x2="100" y2="125"/>'
        '<line x1="100" y1="80" x2="120" y2="105"/>'
        '</g>'
    ),
    "Cartographer": (
        '<g stroke="currentColor" fill="none" stroke-width="8" stroke-linejoin="round">'
        '<circle cx="100" cy="100" r="70"/>'
        '<ellipse cx="100" cy="100" rx="30" ry="70"/>'
        '<line x1="30" y1="100" x2="170" y2="100"/>'
        '<path d="M75 50 L100 30 L125 50" stroke-linecap="round"/>'
        '</g>'
    ),
    "Fixer": (
        '<g stroke="currentColor" fill="none" stroke-width="8" stroke-linecap="round" stroke-linejoin="round">'
        '<line x1="35" y1="35" x2="165" y2="165"/>'
        '<line x1="165" y1="35" x2="35" y2="165"/>'
        '<circle cx="100" cy="100" r="14" fill="currentColor" stroke="none"/>'
        '</g>'
    ),
    "Connector": (
        '<g stroke="currentColor" fill="none" stroke-width="8" stroke-linejoin="round" stroke-linecap="round">'
        '<path d="M30 150 L60 90 L80 110 L100 60 L120 100 L150 75 L170 130"/>'
        '<path d="M105 60 Q115 35 130 50 L120 70 Z" fill="currentColor" stroke="none"/>'
        '</g>'
    ),
    "Wildcard": (
        '<g stroke="currentColor" fill="currentColor" stroke-width="6" stroke-linejoin="round">'
        '<path d="M115 25 L55 110 L92 110 L80 175 L145 90 L108 90 L115 25 Z"/>'
        '</g>'
    ),
    "Generalist": (
        '<g stroke="currentColor" fill="none" stroke-width="8" stroke-linejoin="round">'
        '<circle cx="100" cy="100" r="70"/>'
        '<path d="M100 30 Q65 65 100 100 Q135 135 100 170"/>'
        '<circle cx="100" cy="65" r="9" fill="currentColor" stroke="none"/>'
        '<circle cx="100" cy="135" r="9" fill="currentColor" stroke="none"/>'
        '</g>'
    ),
    "Maverick": (
        '<g stroke="currentColor" fill="none" stroke-width="8" stroke-linejoin="round">'
        '<circle cx="100" cy="105" r="55"/>'
        '<circle cx="100" cy="105" r="30"/>'
        '<circle cx="100" cy="105" r="10" fill="currentColor" stroke="none"/>'
        '<path d="M65 60 L75 40 L85 60"/>'
        '<path d="M115 60 L125 40 L135 60"/>'
        '</g>'
    ),
    "Newcomer": (
        '<g stroke="currentColor" fill="none" stroke-width="8" stroke-linejoin="round" stroke-linecap="round">'
        '<path d="M30 130 Q100 50 170 130"/>'
        '<line x1="100" y1="40" x2="100" y2="65"/>'
        '<line x1="55" y1="65" x2="70" y2="80"/>'
        '<line x1="145" y1="65" x2="130" y2="80"/>'
        '<line x1="30" y1="155" x2="170" y2="155"/>'
        '</g>'
    ),
}


def _fit_class_name(name):
    label = (name or "").replace("The ", "").strip().upper()
    words = label.split()
    if len(label) <= 11:
        return [label]
    if len(words) >= 2:
        mid = max(1, len(words) // 2)
        line1 = " ".join(words[:mid])
        line2 = " ".join(words[mid:])
        if abs(len(line1) - len(line2)) > 5 and len(words) >= 3:
            line1 = " ".join(words[:mid + 1])
            line2 = " ".join(words[mid + 1:])
        return [line1, line2]
    return [label]


def _escape_xml(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def render_share_card_svg(classy, name_label=""):
    """Generate share card SVG. Instagram 4:5 (1080x1350). Diagonal gradient background.
    Icon and level pill text use the same gradient. Two-line titles wrap cleanly with no overlap."""
    primary = classy.get("primary", "Newcomer")
    icon_raw = ICON_SVG.get(primary, ICON_SVG.get("Newcomer", ""))
    # Substitute currentColor with the shared gradient url so the icon paints with the gradient.
    icon = icon_raw.replace("currentColor", "url(#nimbus-bg)")

    top_color, bot_color = NEON_GRADIENT.get(primary, ("#C8FF00", "#9CCC00"))
    class_name = classy.get("class_name", "The Newcomer")
    name_lines = _fit_class_name(class_name)
    level = (classy.get("level", "Nimbus Curious") or "").upper().replace("NIMBUS ", "")
    trait = classy.get("class_trait", "")
    secondary = classy.get("secondary", "")
    name_label = (name_label or _detect_user_name() or "Adventurer")

    # Vertical layout, anchored from the bearer line. Gives clean 10px gap from bearer to title.
    bearer_y = 785
    if len(name_lines) == 1:
        headline_size = 122
        headline_top = 900       # cap-top ~= 808, bearer descender ~793 -> 15px gap
        line_height = 0
    else:
        headline_size = 100
        headline_top = 880       # cap-top ~= 805, bearer descender ~793 -> 12px gap, safe
        line_height = 88         # cap-height 75, gap between lines ~ 13px, no overlap

    headline_parts = []
    for i, line in enumerate(name_lines):
        y = headline_top + i * line_height
        headline_parts.append(
            '<text x="540" y="' + str(y) + '" text-anchor="middle" '
            'font-family="Inter, Helvetica Neue, Arial Black, sans-serif" font-weight="900" '
            'font-style="italic" font-size="' + str(headline_size) + '" fill="#0A0A0A" letter-spacing="-2">' + _escape_xml(line) + '</text>'
        )

    last_y = headline_top + (len(name_lines) - 1) * line_height
    pill_y = last_y + 75
    trait_y = pill_y + 90
    arche_y = trait_y + 60

    top_line = "BY THE ORDER OF NIMBUS"
    bearer_line = _escape_xml(name_label.title()) + " bears the title of"

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 1080 1350" width="1080" height="1350">'
        '<defs>'
        '<linearGradient id="nimbus-bg" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0%" stop-color="' + top_color + '"/>'
        '<stop offset="100%" stop-color="' + bot_color + '"/>'
        '</linearGradient>'
        '</defs>'
        '<rect width="1080" height="1350" fill="url(#nimbus-bg)"/>'
        '<text x="540" y="100" text-anchor="middle" font-family="Inter, sans-serif" font-weight="800" '
        'font-size="26" fill="#0A0A0A" letter-spacing="8">' + top_line + '</text>'
        '<g transform="translate(540, 410)">'
        '<circle r="280" fill="#0A0A0A"/>'
        '<g transform="translate(-255, -255) scale(2.55)">' + icon + '</g>'
        '</g>'
        '<text x="540" y="' + str(bearer_y) + '" text-anchor="middle" font-family="Inter, sans-serif" font-weight="700" '
        'font-size="34" fill="#0A0A0A" letter-spacing="0">' + bearer_line + '</text>'
        + "".join(headline_parts) +
        '<g transform="translate(540, ' + str(pill_y) + ')">'
        '<rect x="-220" y="-32" width="440" height="64" rx="32" fill="#0A0A0A"/>'
        '<text x="0" y="10" text-anchor="middle" font-family="Inter, sans-serif" font-weight="800" '
        'font-size="26" fill="url(#nimbus-bg)" letter-spacing="4">LEVEL: ' + _escape_xml(level) + '</text>'
        '</g>'
        '<text x="540" y="' + str(trait_y) + '" text-anchor="middle" font-family="Georgia, serif" font-style="italic" '
        'font-size="28" fill="#0A0A0A">' + _escape_xml(trait) + '</text>'
        '<text x="540" y="' + str(arche_y) + '" text-anchor="middle" font-family="Inter, sans-serif" font-weight="700" '
        'font-size="22" fill="#0A0A0A" letter-spacing="6">' + primary.upper() + '  &#215;  ' + secondary.upper() + '</text>'
        '<image x="430" y="1235" width="220" height="100" preserveAspectRatio="xMidYMid meet" '
        'href="data:image/png;base64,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AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAADd7EDoAAABE0lEQVQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAACgoP8Hp3p3cqp25v4AAAAASUVORK5CYII="/>'
        '</svg>'
    )
    return svg
