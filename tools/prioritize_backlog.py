"""
prioritize_backlog tool — scores and ranks backlog items.

RICE scoring:
  Reach    = feedback_count (distinct customers who mentioned this item's themes/tags)
  Impact   = business_value_score (1-10 from backlog)
  Confidence = confidence_score / 10 (fractional)
  Effort   = effort_points (story points; 0-effort items are flagged, excluded from division)

  RICE = (Reach * Impact * Confidence) / max(Effort, 1)

Flags applied:
  - dependency_conflict: has unresolved deps (dep not in done status) when include_dependency_check=True
  - stale: last_updated > 90 days before current sprint start (2026-05-12)
  - unestimated: effort_points == 0
  - no_customer_signal: 0 feedback mentions
  - executive_priority: has "executive-priority" tag (flagged AND boosted 20%)
"""

from datetime import date, datetime
from typing import Any


SPRINT_START = date(2026, 5, 12)
STALE_THRESHOLD_DAYS = 90


def _days_since_update(last_updated: str) -> int:
    try:
        d = datetime.strptime(last_updated, "%Y-%m-%d").date()
        return (SPRINT_START - d).days
    except (ValueError, TypeError):
        return 0


def _map_feedback_to_items(backlog: list[dict], feedback: list[dict]) -> dict[str, int]:
    """Count distinct customers who mentioned each backlog item via tag/keyword matching."""
    # Build a mapping of item_id -> set of customer_ids
    mentions: dict[str, set] = {item["id"]: set() for item in backlog}

    # Keywords derived from tags on backlog items
    tag_to_items: dict[str, list[str]] = {}
    for item in backlog:
        for tag in item.get("tags", []):
            tag_to_items.setdefault(tag.lower(), []).append(item["id"])
        # Also map by title keywords
        words = item["title"].lower().split()
        for w in words:
            if len(w) > 4:
                tag_to_items.setdefault(w, []).append(item["id"])

    for fb in feedback:
        text_lower = fb.get("text", "").lower()
        cust = fb.get("customer_id", "")
        for keyword, item_ids in tag_to_items.items():
            if keyword in text_lower:
                for iid in item_ids:
                    mentions[iid].add(cust)

    # Also use requester field — if requester is a CUST-XX, count them
    for item in backlog:
        req = item.get("requester", "")
        if req.startswith("CUST-"):
            cust_id = req.split()[0]
            mentions[item["id"]].add(cust_id)

    return {iid: len(custs) for iid, custs in mentions.items()}


def _resolve_statuses(backlog: list[dict]) -> dict[str, str]:
    return {item["id"]: item["status"] for item in backlog}


def compute_prioritized_backlog(
    backlog: list[dict],
    feedback: list[dict],
    method: str = "rice",
    squad_filter: str | None = None,
    status_filter: list[str] | None = None,
    include_dependency_check: bool = True,
    deprioritize_blocked: bool = True,
) -> dict[str, Any]:
    """Core logic: score and rank backlog items."""

    # Filter
    items = list(backlog)
    if squad_filter:
        items = [i for i in items if i.get("squad_assignment") == squad_filter]
    if status_filter:
        items = [i for i in items if i.get("status") in status_filter]

    statuses = _resolve_statuses(backlog)  # uses full backlog for dep resolution
    feedback_reach = _map_feedback_to_items(items, feedback)

    scored = []
    for item in items:
        iid = item["id"]
        effort = item.get("effort_points", 0)
        bv = item.get("business_value_score", 5)
        conf = item.get("confidence_score", 5)
        reach = feedback_reach.get(iid, 0)

        flags = []

        # Flags
        if effort == 0:
            flags.append("unestimated")
        if reach == 0:
            flags.append("no_customer_signal")
        if _days_since_update(item.get("last_updated", "")) >= STALE_THRESHOLD_DAYS:
            flags.append("stale")

        has_exec_priority = "executive-priority" in item.get("tags", [])
        if has_exec_priority:
            flags.append("executive_priority")

        # Dependency check
        blocked = False
        unresolved_deps = []
        if include_dependency_check:
            for dep_id in item.get("dependencies", []):
                dep_status = statuses.get(dep_id)
                if dep_status is None or dep_status != "done":
                    unresolved_deps.append(dep_id)
            if unresolved_deps:
                flags.append("dependency_conflict")
                blocked = True

        # Score
        if method == "rice":
            # RICE = (Reach * Impact * Confidence%) / Effort
            score = (reach * bv * (conf / 10.0)) / max(effort, 1)
            if has_exec_priority:
                score *= 1.2
            if blocked and deprioritize_blocked:
                score *= 0.5
        elif method == "weighted":
            # Business value + confidence, penalized by effort
            score = (bv * 2 + conf) / max(effort, 1)
            if has_exec_priority:
                score *= 1.2
            if blocked and deprioritize_blocked:
                score *= 0.5
        elif method == "fifo":
            # Earlier requested = higher priority
            try:
                rd = datetime.strptime(item.get("requested_date", "2099-01-01"), "%Y-%m-%d").date()
                score = -((rd - date(2020, 1, 1)).days)
            except (ValueError, TypeError):
                score = 0.0
        else:
            score = bv  # fallback

        scored.append({
            "id": iid,
            "title": item["title"],
            "status": item["status"],
            "priority": item["priority"],
            "squad": item.get("squad_assignment"),
            "effort_points": effort,
            "business_value_score": bv,
            "confidence_score": conf,
            "feedback_reach": reach,
            "score": round(score, 3),
            "flags": flags,
            "unresolved_deps": unresolved_deps,
            "tags": item.get("tags", []),
        })

    # Sort by score descending (secondary: priority enum rank)
    priority_order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    scored.sort(
        key=lambda x: (-x["score"], priority_order.get(x["priority"], 9))
    )

    # Add rank
    for rank, s in enumerate(scored, 1):
        s["rank"] = rank

    # Summarise anomalies
    anomalies = {
        "stale_items": [s["id"] for s in scored if "stale" in s["flags"]],
        "unestimated_items": [s["id"] for s in scored if "unestimated" in s["flags"]],
        "blocked_items": [s["id"] for s in scored if "dependency_conflict" in s["flags"]],
        "no_customer_signal": [s["id"] for s in scored if "no_customer_signal" in s["flags"]],
        "executive_priority_items": [s["id"] for s in scored if "executive_priority" in s["flags"]],
    }

    return {
        "method": method,
        "filters_applied": {
            "squad": squad_filter,
            "status": status_filter,
            "include_dependency_check": include_dependency_check,
            "deprioritize_blocked": deprioritize_blocked,
        },
        "total_items": len(scored),
        "ranked_items": scored,
        "anomaly_summary": anomalies,
    }
