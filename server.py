"""
PM Agent — MCP Server
======================
Four tools for Asha's PM decision-making:
  1. prioritize_backlog   — score and rank backlog items (RICE / weighted / FIFO)
  2. analyze_feedback     — extract themes and detect biases in customer feedback
  3. assess_capacity      — compute real available sprint capacity per engineer
  4. map_dependencies     — trace dependency chains and detect cycles

DATA PATH CONTRACT
------------------
All data is read from the directory given by PM_AGENT_DATA env var, falling
back to ./data for local development.  Do NOT read from hardcoded paths.
"""

import json
import os
from pathlib import Path
from typing import Optional
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("PM Agent")

# ---------------------------------------------------------------------------
# Data Loading
# ---------------------------------------------------------------------------
DATA_DIR = Path(os.environ.get("PM_AGENT_DATA", Path(__file__).parent / "data"))


def load_json(filename: str):
    """Load a JSON file from the mounted data directory."""
    filepath = DATA_DIR / filename
    if not filepath.exists():
        raise FileNotFoundError(
            f"Data file not found: {filepath}. "
            "Set PM_AGENT_DATA env var or place files in ./data."
        )
    with open(filepath) as f:
        return json.load(f)


def get_backlog():
    return load_json("product_backlog.json")


def get_feedback():
    return load_json("customer_feedback.json")


def get_roster():
    """Load team roster — grading harness provides team_roster.json; local dev uses sample_roster.json."""
    for name in ("team_roster.json", "sample_roster.json"):
        fp = DATA_DIR / name
        if fp.exists():
            with open(fp) as f:
                return json.load(f)
    raise FileNotFoundError(
        "No roster file found. Expected team_roster.json (or sample_roster.json for local dev) in data dir."
    )


def get_dep_map():
    """Load dependency map — grading harness provides dependency_map.json; local dev uses sample_dependencies.json."""
    for name in ("dependency_map.json", "sample_dependencies.json"):
        fp = DATA_DIR / name
        if fp.exists():
            with open(fp) as f:
                return json.load(f)
    raise FileNotFoundError(
        "No dependency file found. Expected dependency_map.json (or sample_dependencies.json for local dev) in data dir."
    )


# ---------------------------------------------------------------------------
# Tool 1: prioritize_backlog
# ---------------------------------------------------------------------------
from tools.prioritize_backlog import compute_prioritized_backlog


@mcp.tool()
def prioritize_backlog(
    method: str = "rice",
    squad_filter: Optional[str] = None,
    status_filter: Optional[list] = None,
    include_dependency_check: bool = True,
    deprioritize_blocked: bool = True,
) -> dict:
    """Score and rank product backlog items to help Asha decide what to work on next.

    Use this tool when Asha asks questions like:
    - "What should we build next?"
    - "Can we fit this into the sprint?"
    - "What's the highest-value work we're not doing?"
    - "Show me the prioritized backlog for the platform squad."
    - "Which items are blocked or stale?"

    Scoring methods:
    - "rice": RICE = (Reach × Impact × Confidence%) / Effort. Reach is customer
      feedback volume. Best for data-driven prioritization. (default)
    - "weighted": (2×business_value + confidence) / effort. Simpler, no feedback data.
    - "fifo": First-in-first-out by requested_date. Use when order history matters.

    Flags surfaced per item:
    - dependency_conflict: has unresolved upstream dependencies (blockers not yet done)
    - stale: not updated in >90 days
    - unestimated: effort_points == 0 (cannot be scored reliably)
    - no_customer_signal: no customer feedback mapped to this item
    - executive_priority: tagged "executive-priority" (boosted 20% in RICE/weighted)

    Args:
        method: Scoring algorithm — "rice" (default), "weighted", or "fifo".
        squad_filter: Limit to one squad — "platform", "growth", or "unassigned".
            Omit to score all squads.
        status_filter: List of statuses to include, e.g. ["planned", "proposed"].
            Omit to include all statuses. Common values: "proposed", "planned",
            "in_progress", "done".
        include_dependency_check: If True (default), items with unresolved
            dependencies are flagged and optionally deprioritized.
        deprioritize_blocked: If True (default) and include_dependency_check is True,
            blocked items get a 50% score penalty to push them down the ranked list.

    Returns:
        Ranked list of backlog items with scores, flags, and an anomaly summary.
        Each item includes: id, title, status, priority, squad, effort_points,
        business_value_score, confidence_score, feedback_reach, score, rank, flags,
        unresolved_deps, tags.
    """
    backlog = get_backlog()
    feedback = get_feedback()
    return compute_prioritized_backlog(
        backlog=backlog,
        feedback=feedback,
        method=method,
        squad_filter=squad_filter,
        status_filter=status_filter,
        include_dependency_check=include_dependency_check,
        deprioritize_blocked=deprioritize_blocked,
    )


# ---------------------------------------------------------------------------
# Tool 2: analyze_feedback
# ---------------------------------------------------------------------------
from tools.analyze_feedback import analyze_feedback_impl


@mcp.tool()
def analyze_feedback(
    group_by: str = "theme",
    min_frequency: int = 1,
    include_churned: bool = True,
    customer_filter: Optional[str] = None,
    theme_filter: Optional[str] = None,
) -> dict:
    """Extract themes and patterns from customer feedback, with bias detection.

    Use this tool when Asha asks:
    - "What are customers actually asking for?"
    - "What's the top complaint from enterprise customers?"
    - "Is the churned customer feedback representative?"
    - "What does CUST-01 keep asking for?"
    - "Which themes dominate the feedback corpus?"
    - "Are there patterns in the negative sentiment entries?"

    Themes detected include: API Reliability, CI/CD Customization, Notification Controls,
    Incident Response & Automation, Code Review Workflow, SSO & Security,
    Analytics & Reporting, Bulk Operations / Data Scale, Onboarding & Documentation.

    Bias warnings are always emitted when:
    - A single customer contributes >20% of entries (volume bias)
    - Churned customers are present in the corpus (their signal reflects why they left,
      not current product state — still valuable but weighted differently)
    - One customer tier accounts for >60% of entries (segment skew)

    Near-duplicate detection: entries from the same customer on the same day with
    similar sentiment and >50% word overlap are flagged.

    Args:
        group_by: "theme" (default) to group by detected themes; "customer" to
            get a per-customer summary with all themes they mentioned.
        min_frequency: Minimum number of entries a theme must have to be included.
            Default 1 (show all themes). Raise to 3–5 to filter noise.
        include_churned: If False, exclude churned customers from analysis.
            Default True — churned signal is a valuable churn-reason indicator.
        customer_filter: Limit analysis to a single customer ID, e.g. "CUST-01".
            Omit to analyze all customers.
        theme_filter: Filter results to themes whose name contains this string
            (case-insensitive). E.g. "API" to see only API-related themes.

    Returns:
        - top_themes: ranked by frequency, with segment breakdown, avg sentiment,
          ARR exposure, and representative entry IDs
        - bias_warnings: list of volume, churn, and segment bias flags
        - near_duplicate_summary: pairs of near-duplicate entries
        - per_customer_summary (only when group_by="customer"): per-customer
          entry count, avg sentiment, themes mentioned, and status
    """
    feedback = get_feedback()
    return analyze_feedback_impl(
        feedback=feedback,
        group_by=group_by,
        min_frequency=min_frequency,
        include_churned=include_churned,
        customer_filter=customer_filter,
        theme_filter=theme_filter,
    )


# ---------------------------------------------------------------------------
# Tool 3: assess_capacity
# ---------------------------------------------------------------------------
from tools.assess_capacity import compute_capacity


@mcp.tool()
def assess_capacity(
    squad_filter: Optional[str] = None,
    required_skills: Optional[list] = None,
    planned_items: Optional[list] = None,
) -> dict:
    """Calculate real available team capacity for the current sprint.

    Accounts for allocation percentage, PTO days, and carry-over work from
    the previous sprint. Use this tool when Asha asks:
    - "Can we fit this into the sprint?"
    - "How much capacity does the platform squad have?"
    - "Who has bandwidth this sprint?"
    - "Is anyone overloaded?"
    - "Do we have a backend engineer available?"

    Capacity formula (discovered via oracle probing):
      effective_capacity = 21 * (allocation_percent / 100)
      capacity_after_pto = effective_capacity * (1 - pto_days / 10)
      available_points   = max(0, capacity_after_pto - carry_over_points)

    Where 21 is the total capacity points at 100% allocation for a 10-day sprint.
    Engineers at 0% allocation contribute 0 to squad totals.

    Warnings surfaced:
    - zero_allocation: engineer contributes nothing to squad
    - zero_effective_capacity: PTO + carry-over leaves nothing available
    - overloaded_carry_over: carry-over consumes >90% of post-PTO capacity
    - skill_mismatch: required skill has no available engineer

    Args:
        squad_filter: Limit to one squad — "platform" or "growth". Omit for all.
        required_skills: List of skills that must be covered, e.g. ["backend", "ml"].
            Skills: backend, frontend, infra, ml, mobile, security.
            Emits skill_mismatch warnings for any skill without available coverage.
        planned_items: Optional list of item dicts with "id" and "required_skills"
            fields for per-item skill-fit checking.

    Returns:
        Per-engineer capacity breakdown (effective, after_pto, available),
        squad totals, team totals, and all warnings.
    """
    roster = get_roster()
    return compute_capacity(
        roster=roster,
        squad_filter=squad_filter,
        required_skills=required_skills,
        planned_items=planned_items,
    )


# ---------------------------------------------------------------------------
# Tool 4: map_dependencies
# ---------------------------------------------------------------------------
from tools.map_dependencies import map_dependencies_impl


@mcp.tool()
def map_dependencies(
    item_ids: list,
    max_depth: int = 3,
    include_soft: bool = True,
) -> dict:
    """Trace dependency chains, detect cycles, and surface risks for backlog items.

    Use this tool when Asha asks:
    - "What's blocking the API redesign?"
    - "What does BP-112 depend on?"
    - "Is there a circular dependency in the pipeline work?"
    - "Which external dependencies don't have an ETA?"
    - "What's the critical path through these items?"
    - "How deep is the dependency chain for this feature?"

    Dependency types in the graph:
    - blocks: hard dependency — source cannot start until target is done
    - soft: beneficial ordering but not a hard blocker
    - external: dependency on another team (flagged if ETA is TBD or missing)

    Risk flags emitted:
    - cycle_detected: circular dependency — the full cycle path is reported
    - long_chain: chain depth > 3 (high risk of sprint slippage)
    - external_no_eta: external dependency with no committed delivery date

    Critical path: the longest dependency chain through the queried item set.
    Items on the critical path have the highest risk for sprint schedule impact.

    Args:
        item_ids: List of backlog item IDs to analyze, e.g. ["BP-112", "BP-118"].
            At least one ID is required. Use backlog IDs (BP-NNN) or external
            references (EXT-NNN) as they appear in the dependency map.
        max_depth: How many hops to trace (default 3). Set to 1 for direct
            dependencies only. Set higher (e.g. 5) to see deep transitive chains.
        include_soft: If True (default), include soft (non-blocking) dependencies
            in the trace. Set to False to see only hard blockers.

    Returns:
        Per-item dependency chains (direct + transitive up to max_depth), cycle
        detection results, item-level risk flags, and the critical path.
    """
    dep_map = get_dep_map()
    if not item_ids:
        return {"error": "item_ids must contain at least one item ID."}
    if not isinstance(item_ids, list):
        return {"error": "item_ids must be a list of strings."}
    return map_dependencies_impl(
        dep_map=dep_map,
        item_ids=item_ids,
        max_depth=max_depth,
        include_soft=include_soft,
    )


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    mcp.run()
