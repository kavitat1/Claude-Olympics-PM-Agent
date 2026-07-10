"""
assess_capacity tool — compute real available sprint capacity per engineer.

Capacity formula (discovered by probing the Nimbus Oracle):

  total_capacity_points = 21  (at 100% allocation, per sprint of 10 working days)

  Step 1 — Effective capacity (allocation scaling):
    effective_capacity = total_capacity_points * (allocation_percent / 100)

  Step 2 — PTO deduction (pro-rated over 10-day sprint):
    pto_deduction = effective_capacity * (pto_days / 10)
    capacity_after_pto = effective_capacity - pto_deduction
                       = effective_capacity * (1 - pto_days/10)

  Step 3 — Carry-over deduction:
    available_points = capacity_after_pto - carry_over_points

  Floor at 0 (cannot go negative).

  Engineers at 0% allocation contribute 0 to squad totals.

Skill-fit warnings: if a planned item requires a skill none of the available
engineers possess, emit a skill_mismatch warning.
"""

from typing import Any


TOTAL_CAPACITY_POINTS = 21  # at 100% allocation for a 10-day sprint
SPRINT_DAYS = 10
OVERLOAD_THRESHOLD = 0.9  # >90% of effective used = overloaded warning


def _compute_engineer_capacity(eng: dict) -> dict[str, Any]:
    name = eng.get("engineer_id") or eng.get("name", "unknown")
    squad = eng.get("squad", "unassigned")
    # Support both oracle field names and sample_roster.json field names
    allocation = eng.get("allocation_percent") or eng.get("sprint_allocation_percent", 100)
    pto_days = eng.get("pto_days") or eng.get("pto_days_this_sprint", 0)
    # carry_over_points is a scalar OR derived from carry_over_items list
    carry_over_raw = eng.get("carry_over_points")
    if carry_over_raw is None:
        carry_items = eng.get("carry_over_items", [])
        carry_over_raw = sum(item.get("points", 0) for item in carry_items)
    carry_over = carry_over_raw
    skills = eng.get("skills", [])

    # Step 1: effective capacity scaled by allocation
    effective = TOTAL_CAPACITY_POINTS * (allocation / 100.0)

    # Step 2: PTO pro-rated over sprint
    pto_fraction = min(pto_days, SPRINT_DAYS) / SPRINT_DAYS
    capacity_after_pto = effective * (1 - pto_fraction)

    # Step 3: subtract carry-over
    available = max(0.0, capacity_after_pto - carry_over)

    warnings = []
    if allocation == 0:
        warnings.append("zero_allocation")
    if available <= 0 and allocation > 0:
        warnings.append("zero_effective_capacity")
    if carry_over > 0 and capacity_after_pto > 0:
        carry_pct = carry_over / capacity_after_pto
        if carry_pct > OVERLOAD_THRESHOLD:
            warnings.append("overloaded_carry_over")

    return {
        "engineer_id": name,
        "squad": squad,
        "allocation_percent": allocation,
        "pto_days": pto_days,
        "carry_over_points": carry_over,
        "skills": skills,
        "total_capacity_points": TOTAL_CAPACITY_POINTS,
        "effective_capacity": round(effective, 2),
        "capacity_after_pto": round(capacity_after_pto, 2),
        "available_points": round(available, 2),
        "warnings": warnings,
    }


def compute_capacity(
    roster: list[dict],
    squad_filter: str | None = None,
    required_skills: list[str] | None = None,
    planned_items: list[dict] | None = None,
) -> dict[str, Any]:
    """Compute sprint capacity for all engineers, with optional filters and skill checks."""

    engineers = []
    for eng in roster:
        cap = _compute_engineer_capacity(eng)
        if squad_filter and cap["squad"] != squad_filter:
            continue
        engineers.append(cap)

    # Aggregate by squad
    squad_totals: dict[str, dict] = {}
    for eng in engineers:
        sq = eng["squad"]
        if sq not in squad_totals:
            squad_totals[sq] = {
                "squad": sq,
                "engineer_count": 0,
                "total_effective_capacity": 0.0,
                "total_available_points": 0.0,
                "total_carry_over": 0.0,
            }
        if eng["allocation_percent"] > 0:
            squad_totals[sq]["engineer_count"] += 1
            squad_totals[sq]["total_effective_capacity"] += eng["effective_capacity"]
            squad_totals[sq]["total_available_points"] += eng["available_points"]
            squad_totals[sq]["total_carry_over"] += eng["carry_over_points"]

    # Round squad totals
    for sq_data in squad_totals.values():
        sq_data["total_effective_capacity"] = round(sq_data["total_effective_capacity"], 2)
        sq_data["total_available_points"] = round(sq_data["total_available_points"], 2)
        sq_data["total_carry_over"] = round(sq_data["total_carry_over"], 2)

    # Team totals (across all squads, only allocated engineers)
    allocated = [e for e in engineers if e["allocation_percent"] > 0]
    team_total = {
        "total_engineers": len(allocated),
        "total_effective_capacity": round(sum(e["effective_capacity"] for e in allocated), 2),
        "total_available_points": round(sum(e["available_points"] for e in allocated), 2),
        "total_carry_over_points": round(sum(e["carry_over_points"] for e in allocated), 2),
    }

    # Collect all warnings
    capacity_warnings = []
    for eng in engineers:
        for w in eng["warnings"]:
            capacity_warnings.append({
                "engineer_id": eng["engineer_id"],
                "warning_type": w,
                "detail": _warning_detail(w, eng),
            })

    # Skill mismatch check
    skill_warnings = []
    if required_skills:
        available_skills: set[str] = set()
        for eng in engineers:
            if eng["available_points"] > 0:
                available_skills.update(eng["skills"])
        for skill in required_skills:
            if skill not in available_skills:
                skill_warnings.append({
                    "warning_type": "skill_mismatch",
                    "skill": skill,
                    "detail": f"No engineer with '{skill}' skill has available capacity this sprint.",
                })

    # Planned items skill check
    if planned_items:
        for item in planned_items:
            req = item.get("required_skills", [])
            for skill in req:
                capable = [
                    e for e in engineers
                    if skill in e["skills"] and e["available_points"] > 0
                ]
                if not capable:
                    skill_warnings.append({
                        "warning_type": "skill_mismatch",
                        "item_id": item.get("id", "?"),
                        "skill": skill,
                        "detail": f"Item {item.get('id', '?')} requires '{skill}' but no available engineer has it.",
                    })

    return {
        "sprint_context": {
            "sprint": "Sprint 47",
            "sprint_days": SPRINT_DAYS,
            "total_capacity_points_at_100pct": TOTAL_CAPACITY_POINTS,
        },
        "engineers": engineers,
        "squad_totals": list(squad_totals.values()),
        "team_total": team_total,
        "capacity_warnings": capacity_warnings,
        "skill_warnings": skill_warnings,
        "formula_applied": (
            "effective = 21 * (allocation/100); "
            "after_pto = effective * (1 - pto_days/10); "
            "available = max(0, after_pto - carry_over_points)"
        ),
    }


def _warning_detail(warning: str, eng: dict) -> str:
    if warning == "zero_allocation":
        return f"{eng['engineer_id']} is at 0% allocation — contributes 0 to squad capacity."
    if warning == "zero_effective_capacity":
        return (
            f"{eng['engineer_id']} has 0 available points after PTO and carry-over deductions "
            f"(PTO: {eng['pto_days']} days, carry-over: {eng['carry_over_points']} pts)."
        )
    if warning == "overloaded_carry_over":
        return (
            f"{eng['engineer_id']} carry-over ({eng['carry_over_points']} pts) consumes "
            f">{int(OVERLOAD_THRESHOLD*100)}% of their post-PTO capacity."
        )
    return warning
