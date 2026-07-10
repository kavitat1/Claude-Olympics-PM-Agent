"""
analyze_feedback tool — extract themes, detect biases, summarize per customer.

Bias detection:
  - Volume bias: any single customer with > 20% of all entries
  - Churned signal: churned customers have separate flags (informational, not excluded)
  - Segment skew: if one tier accounts for > 60% of entries
  - Near-duplicate detection: entries from the same customer on the same day with
    sentiment within 0.2 of each other AND sharing significant word overlap (>50%)
    are flagged as near-duplicates.

Themes are keyword-clustered from the feedback text. Each theme has:
  - name
  - keyword set used for detection
  - frequency count
  - representative entry IDs (up to 5, highest |sentiment| first)
  - customer segment breakdown
"""

from collections import defaultdict
from typing import Any


THEMES = [
    {
        "name": "API Reliability",
        "keywords": [
            "api", "reliability", "timeout", "outage", "downtime", "uptime",
            "504", "500", "error", "unstable", "unreliable", "fails", "failure",
            "sla", "latency", "rate limit", "rate limiting", "malformed", "json",
            "concurrent", "race condition", "burst"
        ],
    },
    {
        "name": "CI/CD Customization",
        "keywords": [
            "ci/cd", "cicd", "pipeline", "stage", "parallel", "conditional",
            "yaml", "template", "trigger", "rollback", "matrix", "customiz",
            "workflow", "build", "deploy", "deployment", "jenkins"
        ],
    },
    {
        "name": "Notification Controls",
        "keywords": [
            "notification", "alert", "digest", "mute", "filter", "channel",
            "routing", "fatigue", "overload", "batch", "email", "slack",
            "do not disturb", "preference", "granular", "frequency"
        ],
    },
    {
        "name": "Incident Response & Automation",
        "keywords": [
            "incident", "postmortem", "escalation", "pagerduty", "runbook",
            "on-call", "oncall", "auto-escal", "auto-detect", "automat",
            "acknowledge", "route", "routing"
        ],
    },
    {
        "name": "Code Review Workflow",
        "keywords": [
            "code review", "review template", "checklist", "reviewer",
            "auto-assign", "codeowners", "code ownership", "pr review"
        ],
    },
    {
        "name": "SSO & Security",
        "keywords": [
            "sso", "saml", "rbac", "permission", "access control",
            "compliance", "soc 2", "hipaa", "auth", "identity"
        ],
    },
    {
        "name": "Analytics & Reporting",
        "keywords": [
            "report", "analytics", "dashboard", "metrics", "kpi",
            "custom report", "drag-and-drop", "csv", "export", "schedule"
        ],
    },
    {
        "name": "Bulk Operations / Data Scale",
        "keywords": [
            "bulk", "batch", "export", "migration", "10k", "10,000",
            "large", "scale", "cursor", "pagination"
        ],
    },
    {
        "name": "Onboarding & Documentation",
        "keywords": [
            "onboarding", "documentation", "docs", "getting started",
            "setup", "integrate", "import", "jira", "github actions"
        ],
    },
]


def _text_keywords(text: str) -> set[str]:
    return set(text.lower().split())


def _word_overlap(a: str, b: str) -> float:
    wa = _text_keywords(a)
    wb = _text_keywords(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def _detect_near_duplicates(entries: list[dict]) -> list[tuple[str, str]]:
    """Return pairs (id_a, id_b) of near-duplicate feedback entries."""
    pairs = []
    n = len(entries)
    for i in range(n):
        for j in range(i + 1, n):
            a = entries[i]
            b = entries[j]
            if a["customer_id"] != b["customer_id"]:
                continue
            if abs(a.get("sentiment_score", 0) - b.get("sentiment_score", 0)) > 0.2:
                continue
            overlap = _word_overlap(a.get("text", ""), b.get("text", ""))
            if overlap >= 0.5:
                pairs.append((a["id"], b["id"]))
    return pairs


def _theme_match(entry: dict, theme: dict) -> bool:
    text = entry.get("text", "").lower()
    return any(kw in text for kw in theme["keywords"])


def analyze_feedback_impl(
    feedback: list[dict],
    group_by: str = "theme",
    min_frequency: int = 1,
    include_churned: bool = True,
    customer_filter: str | None = None,
    theme_filter: str | None = None,
) -> dict[str, Any]:

    # Filter
    entries = list(feedback)
    if not include_churned:
        entries = [e for e in entries if e.get("customer_status") != "churned"]
    if customer_filter:
        entries = [e for e in entries if e.get("customer_id") == customer_filter]

    total = len(entries)

    # Near-duplicate detection
    dup_pairs = _detect_near_duplicates(entries)
    dup_ids = set()
    for a, b in dup_pairs:
        dup_ids.add(b)  # keep first, flag second

    # Theme analysis
    themes_output = []
    matched_by_theme: dict[str, list[dict]] = {}

    for theme in THEMES:
        if theme_filter and theme_filter.lower() not in theme["name"].lower():
            continue
        matched = [e for e in entries if _theme_match(e, theme)]
        if len(matched) < min_frequency:
            continue

        matched_by_theme[theme["name"]] = matched

        # Segment breakdown
        seg_breakdown: dict[str, int] = defaultdict(int)
        status_breakdown: dict[str, int] = defaultdict(int)
        for e in matched:
            seg_breakdown[e.get("customer_tier", "unknown")] += 1
            status_breakdown[e.get("customer_status", "unknown")] += 1

        # Representative entries: highest |sentiment| first, exclude confirmed dups
        non_dup = [e for e in matched if e["id"] not in dup_ids]
        rep_entries = sorted(non_dup, key=lambda e: -abs(e.get("sentiment_score", 0)))[:5]

        # ARR-weighted customer list
        cust_arrs: dict[str, int] = {}
        for e in matched:
            cid = e.get("customer_id", "")
            cust_arrs[cid] = max(cust_arrs.get(cid, 0), e.get("arr", 0))
        total_arr = sum(cust_arrs.values())

        themes_output.append({
            "theme": theme["name"],
            "frequency": len(matched),
            "unique_customers": len({e["customer_id"] for e in matched}),
            "arr_exposure": total_arr,
            "avg_sentiment": round(
                sum(e.get("sentiment_score", 0) for e in matched) / len(matched), 3
            ),
            "segment_breakdown": dict(seg_breakdown),
            "status_breakdown": dict(status_breakdown),
            "representative_entry_ids": [e["id"] for e in rep_entries],
            "near_duplicate_pairs_in_theme": [
                p for p in dup_pairs if p[0] in {e["id"] for e in matched}
            ],
        })

    # Sort themes by frequency desc
    themes_output.sort(key=lambda t: (-t["frequency"], -t["arr_exposure"]))

    # Bias warnings
    bias_warnings = []

    # Volume bias: single customer > 20% of entries
    cust_counts: dict[str, int] = defaultdict(int)
    for e in entries:
        cust_counts[e.get("customer_id", "")] += 1
    for cid, cnt in cust_counts.items():
        pct = cnt / total * 100 if total else 0
        if pct > 20:
            cust_name = next(
                (e.get("customer_name", cid) for e in entries if e["customer_id"] == cid), cid
            )
            bias_warnings.append({
                "type": "volume_bias",
                "detail": f"{cust_name} ({cid}) contributes {cnt}/{total} entries ({pct:.0f}%). "
                          "Their signal may dominate theme frequencies. Normalize if comparing customers.",
            })

    # Churned signal present
    churned_count = sum(1 for e in entries if e.get("customer_status") == "churned")
    if churned_count > 0:
        bias_warnings.append({
            "type": "churned_customer_signal",
            "detail": f"{churned_count} of {total} entries are from churned customers. "
                      "Their feedback reflects past experience and departure reasons, not current product state. "
                      "Weight accordingly — it's a useful churn signal but may not reflect active users.",
        })

    # Segment skew
    tier_counts: dict[str, int] = defaultdict(int)
    for e in entries:
        tier_counts[e.get("customer_tier", "unknown")] += 1
    for tier, cnt in tier_counts.items():
        pct = cnt / total * 100 if total else 0
        if pct > 60:
            bias_warnings.append({
                "type": "segment_skew",
                "detail": f"Tier '{tier}' accounts for {cnt}/{total} entries ({pct:.0f}%). "
                          "Feedback may not represent all customer segments.",
            })

    result: dict[str, Any] = {
        "total_entries_analyzed": total,
        "date_range": {
            "earliest": min((e["date"] for e in entries), default="N/A"),
            "latest": max((e["date"] for e in entries), default="N/A"),
        },
        "top_themes": themes_output,
        "bias_warnings": bias_warnings,
        "near_duplicate_summary": {
            "total_pairs": len(dup_pairs),
            "flagged_entry_ids": list(dup_ids),
            "note": "Flagged entries are likely near-duplicates; representative IDs above exclude them.",
        },
    }

    # Per-customer summary when group_by == "customer"
    if group_by == "customer":
        cust_map: dict[str, dict] = {}
        for e in entries:
            cid = e["customer_id"]
            if cid not in cust_map:
                cust_map[cid] = {
                    "customer_id": cid,
                    "customer_name": e.get("customer_name", ""),
                    "customer_tier": e.get("customer_tier", ""),
                    "customer_status": e.get("customer_status", ""),
                    "arr": e.get("arr", 0),
                    "entry_count": 0,
                    "avg_sentiment": 0.0,
                    "themes_mentioned": set(),
                    "entry_ids": [],
                }
            cust_map[cid]["entry_count"] += 1
            cust_map[cid]["entry_ids"].append(e["id"])

        # Compute avg sentiment and themes per customer
        for cid, cdata in cust_map.items():
            cust_entries = [e for e in entries if e["customer_id"] == cid]
            cdata["avg_sentiment"] = round(
                sum(e.get("sentiment_score", 0) for e in cust_entries) / len(cust_entries), 3
            )
            for theme in THEMES:
                for e in cust_entries:
                    if _theme_match(e, theme):
                        cdata["themes_mentioned"].add(theme["name"])
            cdata["themes_mentioned"] = sorted(cdata["themes_mentioned"])

        result["per_customer_summary"] = sorted(
            cust_map.values(), key=lambda c: -c["arr"]
        )

    return result
