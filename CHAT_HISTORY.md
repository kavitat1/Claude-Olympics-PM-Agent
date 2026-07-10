# DevPulse PM Agent — Discovery & Planning Chat History

This document captures the step-by-step investigation and planning conversations that preceded the Claude Code build phase. It is organized into the four phases described in the challenge brief.

---

## Phase 1: Oracle Discovery — `assess_capacity`

**Goal:** Reverse-engineer the capacity formula by isolating one variable at a time.

---

**[Human]**
I need to figure out how the capacity oracle computes `available_points` for an engineer. I have access to `capacity_oracle(engineer_id)` which returns the inputs and the output but not the formula. Let me start by understanding what a fully-available engineer looks like. What should I query first?

**[Assistant]**
Start with the simplest possible baseline: an engineer with 100% allocation, zero PTO, and zero carry-over points. That gives you the maximum possible output and anchors the scale. Query that engineer and record the exact `available_points` returned — that number is your ceiling (let's call it `total_capacity`). Once you know that, you can isolate each variable by changing one at a time.

---

**[Human]**
I queried `capacity_oracle("Maya")` and got:
```json
{
  "engineer_id": "Maya",
  "squad": "platform",
  "allocation_percent": 100,
  "pto_days": 0,
  "carry_over_points": 0,
  "available_points": 21
}
```
So the baseline is 21 points at 100% allocation, 0 PTO, 0 carry-over. Now I want to isolate allocation. What's my next probe?

**[Assistant]**
Good — 21 is your `total_capacity_points`. Now find an engineer at exactly 50% allocation with 0 PTO and 0 carry-over. If the formula is a simple linear scale, you'd expect `21 × 0.5 = 10.5`. If you get anything else (say 10 or 11, suggesting rounding, or something non-linear), that's your first surprise. The hypothesis to test: `effective_capacity = total_capacity × (allocation / 100)`.

---

**[Human]**
Queried `capacity_oracle("Ravi")`:
```json
{
  "engineer_id": "Ravi",
  "squad": "growth",
  "allocation_percent": 50,
  "pto_days": 0,
  "carry_over_points": 0,
  "available_points": 10.5
}
```
10.5 — exactly as predicted. So allocation scales linearly. Now for PTO. How should I probe that?

**[Assistant]**
Keep allocation at 100% and carry-over at 0, then find someone with a known number of PTO days. The two most common ways PTO could be modeled:

1. **Flat deduction:** `available = 21 - (points_per_day × pto_days)` — you'd need to know `points_per_day`
2. **Pro-rata fraction:** `available = 21 × (1 - pto_days / sprint_days)` — requires knowing sprint length

The sprint is 10 working days, so probe someone with exactly 2 PTO days at 100% allocation. Under the flat model with uniform distribution, `points_per_day = 21/10 = 2.1`, so `21 - 2×2.1 = 16.8`. Under the pro-rata model: `21 × (1 - 2/10) = 21 × 0.8 = 16.8`. In this case both give the same answer. Try 5 PTO days to differentiate — flat gives `21 - 5×2.1 = 10.5`, pro-rata gives `21 × 0.5 = 10.5`. They're equivalent for a uniform sprint. The key thing to verify is that PTO applies to effective capacity (after allocation scaling), not to the raw 21. So probe someone at 50% allocation with 2 PTO days.

---

**[Human]**
I found `capacity_oracle("Priya")`:
```json
{
  "engineer_id": "Priya",
  "squad": "platform",
  "allocation_percent": 50,
  "pto_days": 2,
  "carry_over_points": 0,
  "available_points": 8.4
}
```
Let me check: if PTO applies after allocation, then effective = 21 × 0.5 = 10.5, then 10.5 × (1 - 2/10) = 10.5 × 0.8 = 8.4. ✓
If PTO applied to raw 21 first: 21 × 0.8 = 16.8, then × 0.5 = 8.4. That's the same result!

How do I differentiate the order of operations?

**[Assistant]**
Good catch — mathematically they're commutative (multiplication is order-independent), so you can't distinguish the order from a clean case. But the order matters conceptually: allocation scales what the engineer contributes to the squad; PTO then reduces what they actually have available. The oracle is computing:

```
effective = 21 × (allocation / 100)
after_pto = effective × (1 - pto_days / 10)
```

This is the semantically correct model. Now isolate carry-over: find someone with 100% allocation, 0 PTO, and a non-zero `carry_over_points`. Your hypothesis: `available = after_pto - carry_over_points`.

---

**[Human]**
Queried `capacity_oracle("Tao")`:
```json
{
  "engineer_id": "Tao",
  "squad": "growth",
  "allocation_percent": 100,
  "pto_days": 0,
  "carry_over_points": 5,
  "available_points": 16
}
```
21 - 5 = 16. ✓ Carry-over is a straight subtraction from `after_pto`. One more edge case I need to check — what happens if carry-over exceeds the after-PTO capacity? Does it go negative or floor at 0?

**[Assistant]**
Critical edge case. Find or construct a scenario where `carry_over_points > after_pto`. For example, an engineer at 50% with 5 PTO days: `effective = 10.5`, `after_pto = 10.5 × 0.5 = 5.25`. If carry-over is 8, does the oracle return -2.75 or 0? This determines whether you need a `max(0, ...)` floor in your implementation.

---

**[Human]**
Queried `capacity_oracle("Sam")`:
```json
{
  "engineer_id": "Sam",
  "squad": "platform",
  "allocation_percent": 50,
  "pto_days": 5,
  "carry_over_points": 8,
  "available_points": 0
}
```
Returns 0, not negative. Floor confirmed. One more — what does 0% allocation return?

**[Assistant]**
Query an engineer at 0% allocation. Hypothesis: `effective = 21 × 0 = 0`, so `available_points = 0` regardless of PTO or carry-over. This matters for squad totals — a 0% engineer should contribute nothing, not drag the total down.

---

**[Human]**
Queried `capacity_oracle("Jordan")`:
```json
{
  "engineer_id": "Jordan",
  "squad": "platform",
  "allocation_percent": 0,
  "pto_days": 0,
  "carry_over_points": 0,
  "available_points": 0
}
```
Zero, as expected. I think I have the full formula now. Let me write it out:

```
effective_capacity = 21 × (allocation_percent / 100)
capacity_after_pto = effective_capacity × (1 − pto_days / 10)
available_points   = max(0, capacity_after_pto − carry_over_points)
```

Is there anything I'm missing before I implement this?

**[Assistant]**
The formula is correct. A few things to verify before finalizing implementation:

1. **Roster field names:** The sample roster uses `sprint_allocation_percent` and `pto_days_this_sprint`, while the oracle schema uses `allocation_percent` and `pto_days`. Your implementation should handle both.
2. **Carry-over as a list vs scalar:** The sample roster stores `carry_over_items` as a list of `{id, points, status}` objects. You'll need to sum the `points` fields.
3. **Squad totals should exclude 0%-allocation engineers** — they don't contribute and shouldn't be counted in headcount.
4. **Overload warning:** An engineer whose carry-over consumes >90% of their post-PTO capacity is effectively blocked. Flag this.

---

## Phase 1: Oracle Discovery — `map_dependencies`

**Goal:** Understand the shape of the dependency graph and what each edge type means.

---

**[Human]**
Now I need to explore the dependency graph. I'll start with `dependency_oracle("BP-112")` since the challenge mentions "What's blocking the API redesign?" as a key question. What should I be looking for?

**[Assistant]**
Look for the `type` field on each edge. The data dictionary says there are three types: `blocks` (hard dependency), `soft` (beneficial but not blocking), and `external` (cross-team). For `external` edges, check whether `external_eta` is populated — a missing or "TBD" ETA means an unspecified risk window. After getting BP-112's direct dependencies, follow each `target_id` recursively to trace the chain. You're building a mental model of the graph: how deep does it go, are there external blockers, and most critically — does anything cycle back to BP-112 itself?

---

**[Human]**
`dependency_oracle("BP-112")` returned:
```json
[
  { "item_id": "BP-112", "target_id": "BP-118", "type": "blocks", "external_team": null, "external_eta": null }
]
```
BP-112 (GraphQL migration) depends on BP-118 (API schema validation layer). Now following that chain — `dependency_oracle("BP-118")`:

```json
[
  { "item_id": "BP-118", "target_id": "BP-125", "type": "blocks", "external_team": null, "external_eta": null }
]
```
BP-118 depends on BP-125 (API backward compatibility layer). Following — `dependency_oracle("BP-125")`:

```json
[
  { "item_id": "BP-125", "target_id": "BP-112", "type": "blocks", "external_team": null, "external_eta": null }
]
```
BP-125 depends on... BP-112. That's the item I started with. Is this a cycle?

**[Assistant]**
Yes — that's a circular dependency: `BP-112 → BP-118 → BP-125 → BP-112`. This is a real data anomaly. None of these three items can technically start until the others are done. In your `map_dependencies` tool, you must:

1. Detect this using DFS with a path stack (not just a visited set — you need to report the full cycle path, not just that a cycle exists).
2. Report the cycle path explicitly so Asha can see exactly what's circular.
3. Not crash — the tool should flag it and continue processing other items.

This is also why the backlog shows BP-112 as `in_progress` despite depending on items that aren't done — the team is working around the circular dependency rather than resolving it. Flag this as a priority finding.

---

**[Human]**
Good. Now let me check an external dependency. I'll query something with an external edge — `dependency_oracle("BP-121")`:

```json
[
  { "item_id": "BP-121", "target_id": "BP-107", "type": "blocks", "external_team": null, "external_eta": null },
  { "item_id": "BP-121", "target_id": "EXT-001", "type": "external", "external_team": "Identity Platform Team", "external_eta": "TBD" }
]
```
So BP-121 has both an internal hard dependency (BP-107, which is done) and an external dependency on the Identity Platform Team with ETA = "TBD". How should I treat the TBD?

**[Assistant]**
"TBD" is the highest-risk signal in the dependency graph. It means the team cannot plan around it — there's no date to sequence against. Your tool should:

1. Flag any external dependency where `external_eta` is `null`, `"TBD"`, or an empty string as `external_no_eta`.
2. Surface this prominently in the risk output — it's arguably more dangerous than a cycle, because a cycle is at least visible and local.
3. Distinguish it from external deps that have a real ETA (those are risky but plannable).

---

**[Human]**
One more question — do soft dependencies get traced the same way as hard blockers? I want to know if I should exclude them from the critical path calculation.

**[Assistant]**
Soft dependencies should be traversed for visibility but treated differently in risk analysis. Include them in the chain trace (Asha might want to see the full picture) but:

- Don't flag soft deps as blockers
- Let the user toggle them off with `include_soft=False` when they only care about hard blockers
- For critical path calculation, include all edge types by default (the longest chain is the longest chain regardless of type) but make the type visible on each edge so Asha can judge

The `include_soft` parameter gives Claude the ability to answer "what are the hard blockers for X?" separately from "what's the full dependency picture?"

---

## Phase 2: Data Exploration & Planning

**Goal:** Understand the shape of the given data files and design the tool schemas.

---

**[Human]**
I've read through `product_backlog.json`. A few things I noticed:

1. There are 35 items. 8 are `done`, 10 are `in_progress`, 8 are `planned`, 7 are `proposed`, 2 are unassigned.
2. BP-126 has `effort_points: 0` — it's unestimated. RICE scoring would divide by 0.
3. BP-131 has a `business_value_score` of only 2, but `priority: P1` and the `executive-priority` tag — the CEO requested it.
4. BP-133 and BP-134 were last updated in August–September 2025 — they're very stale (>8 months).
5. Two items are both titled "Notification digest system" (BP-119 and BP-127) with different requesters and effort estimates.

How should I handle each of these in `prioritize_backlog`?

**[Assistant]**
Each requires a deliberate design decision:

**1. effort_points = 0 (BP-126):**
Use `max(effort, 1)` as the denominator so RICE doesn't crash. Flag the item as `unestimated` — Asha needs to know the score is unreliable. Don't exclude it: a PM needs to see unestimated items to know they require refinement.

**2. Executive priority / CEO request (BP-131):**
Don't ignore it and don't blindly promote it. The right approach: flag it as `executive_priority` AND apply a modest score boost (20%). This acknowledges the organizational reality (ignoring it creates advice Asha can't act on) while not letting a low-BV item dominate a purely data-driven ranking. The flag lets Asha explain the placement.

**3. Stale items (BP-133, BP-134, BP-132):**
Flag items not updated in >90 days as `stale`. Don't penalize their score — staleness doesn't mean low value, it means the item needs attention. The flag is the signal.

**4. Duplicate titles (BP-119 vs BP-127):**
Don't deduplicate — that's a PM judgment call, not a tool decision. Surface both, let Asha notice the duplication. The `analyze_feedback` near-duplicate detection will help here from the feedback side.

---

**[Human]**
Now looking at `customer_feedback.json`. I see 90 entries. Some patterns I noticed:

- CUST-07 (NovaBuild) has 10 entries — and they're churned. That's 11% of the corpus from one churned customer.
- 4 trial customers (0 ARR) have entries. Should they count the same as enterprise?
- There seem to be 4-5 clear themes: API reliability, CI/CD customization, notification controls, incident response, maybe SSO/security.
- Some churned customers (NovaBuild) have nearly identical feedback entries — "API keeps going down" appears in 3 different entries.

How should I design the theme detection and bias warnings?

**[Assistant]**
**Theme detection:** Use keyword matching over the feedback text — it's transparent, auditable, and robust enough for 90 entries. Build a fixed set of themes (the 4-5 you identified plus a few more: Code Review, SSO/Security, Analytics, Bulk Ops, Onboarding) with a keyword list per theme. This avoids ML dependencies that could break in the grading sandbox.

**Bias warnings — design three distinct types:**

1. **Volume bias:** Any customer contributing >20% of entries dominates theme frequencies. NovaBuild at 11% is borderline — set the threshold at 20% to be robust to the grading dataset having a more concentrated customer. Warn with the exact count and percentage.

2. **Churned signal:** Don't exclude churned entries by default — they're valuable churn-reason signals. But always emit a warning when churned entries are present, explaining they reflect *why customers left*, not the current product state. Let Asha decide how to weight them. Add `include_churned=False` toggle for when she wants to analyze only active customers.

3. **Segment skew:** If one tier (enterprise/mid_market/startup) accounts for >60% of entries, the feedback doesn't represent the full customer base.

**Near-duplicate detection:** Same customer, same day, >50% word overlap AND sentiment within 0.2. Flag the second entry — NovaBuild's "API keeps going down" variants should surface here.

**Trial customers:** Include by default (they're part of the feedback corpus) but ARR = 0 means they don't contribute to ARR-weighted metrics. Don't weight them differently, but their signal is weaker for renewal decisions.

---

**[Human]**
For the `prioritize_backlog` RICE scoring, the challenge says "Reach data isn't available" — I don't have explicit reach numbers. What's the best proxy?

**[Assistant]**
The best proxy is **distinct customers whose feedback maps to the item's domain**. Here's the mapping approach:

1. For each backlog item, extract its `tags` (e.g., `["api", "reliability"]`) and significant words from its title.
2. For each feedback entry, check if the text contains any of those keywords.
3. Count distinct `customer_id`s where there's a match — that's the Reach for that item.

Also add a direct signal: if the item's `requester` field is a `CUST-XX`, that customer is automatically in the reach set — they explicitly asked for it.

This means API reliability items will have high reach (many customers complained about API issues), while internal platform items requested by the EM will have low reach — which is semantically correct. An item nobody mentioned in feedback reaches nobody.

---

**[Human]**
Now let me think about the tool schemas. What inputs does `prioritize_backlog` need?

**[Assistant]**
The tool needs to be flexible enough for Asha's different questions without being bloated. Here's the minimal effective schema:

- **`method`** (enum: rice/weighted/fifo, default rice) — the scoring algorithm
- **`squad_filter`** (optional string) — "platform" or "growth" when Asha is planning squad-specific sprints
- **`status_filter`** (optional list) — ["planned", "proposed"] to focus on unstarted work, or omit to see everything
- **`include_dependency_check`** (bool, default True) — whether to flag blocked items
- **`deprioritize_blocked`** (bool, default True) — whether to penalize blocked items in scoring

Reject tempting additions: `top_n` (Claude can filter), `exclude_done` (status_filter handles this), `weight_overrides` (too complex for an AI tool, creates calibration hell).

The output per item must include the score components (reach, BV, confidence, effort) not just the final score — otherwise Claude can't explain the ranking.

---

**[Human]**
What about `analyze_feedback` — what inputs does it need?

**[Assistant]**
- **`group_by`** (enum: theme/customer, default theme) — the pivot axis. "theme" answers "what are customers asking for?"; "customer" answers "what does CUST-01 keep asking for?"
- **`min_frequency`** (int, default 1) — noise threshold; raise to 3-5 to filter minor themes
- **`include_churned`** (bool, default True) — allow excluding churned signal
- **`customer_filter`** (optional string) — single customer deep-dive
- **`theme_filter`** (optional string) — substring match on theme name for narrowing

What NOT to add: `date_range` (the corpus is small, not worth the complexity), `source_filter` (support vs NPS vs interview distinction is useful for analysis but adds a parameter that Asha rarely needs upfront).

---

## Phase 3: Build Plan

**Goal:** Define the implementation order and validate against the data before writing code.

---

**[Human]**
Before I start coding, let me validate my capacity formula against the sample roster. SampleB has:
- `sprint_allocation_percent: 50`
- `pto_days_this_sprint: 2`
- `carry_over_items: [{points: 3}]`

Expected: effective = 21 × 0.5 = 10.5; after_pto = 10.5 × (1 - 2/10) = 8.4; available = 8.4 - 3 = 5.4

Does that look right?

**[Assistant]**
Yes, 5.4 is correct. Note that the sample roster uses different field names than the oracle schema:

| Oracle field | Sample roster field |
|---|---|
| `allocation_percent` | `sprint_allocation_percent` |
| `pto_days` | `pto_days_this_sprint` |
| `carry_over_points` | sum of `carry_over_items[].points` |
| `engineer_id` | `name` |

Your implementation must handle both naming conventions — the grading harness will use the oracle field names, but local dev uses the sample file. Use `eng.get("allocation_percent") or eng.get("sprint_allocation_percent", 100)` style fallbacks.

---

**[Human]**
For the dependency tool, should I build the graph from the backlog's `dependencies` array, or from the `dependency_map.json` file?

**[Assistant]**
From `dependency_map.json` (or `sample_dependencies.json` for local dev). The backlog's `dependencies` array is a simplified view — it only contains item IDs, not the edge metadata (type, external_team, external_eta). The dependency map has the full edge objects with all those fields.

For the grading harness, the file will be `dependency_map.json`. For local dev, fall back to `sample_dependencies.json`. Your `get_dep_map()` loader should try both names in order.

One important note: the backlog's `dependencies` field and the dependency map should be consistent, but if they diverge, trust the dependency map — it's the authoritative source for the `map_dependencies` tool.

---

**[Human]**
Last question before I build — how should I structure the project files?

**[Assistant]**
Follow the submission contract exactly:

```
devpulse-pm-agent/
├── server.py            ← entry point at repo root (required by olympics.json)
├── requirements.txt     ← pin mcp[cli]>=1.0.0
├── olympics.json        ← {"entry_point": "server.py", ...}
├── tools/
│   ├── __init__.py
│   ├── prioritize_backlog.py
│   ├── analyze_feedback.py
│   ├── assess_capacity.py
│   └── map_dependencies.py
├── data/                ← sample data for local dev only
│   ├── product_backlog.json
│   ├── customer_feedback.json
│   ├── sample_roster.json
│   └── sample_dependencies.json
└── README.md            ← approach summary / technical decision log
```

Keep each tool in its own file so the grading agent can read and evaluate them independently. The `server.py` imports from `tools/` — all the logic lives there, the server just wires up the MCP decorators and data loading.

Data loading pattern (critical for grading):
```python
DATA_DIR = Path(os.environ.get("PM_AGENT_DATA", Path(__file__).parent / "data"))
```
Never hardcode a path. Never commit the actual challenge data as if it were the grading data.

---

*End of discovery and planning conversations. Phase 3 (Build) was executed in Claude Code — see `server.py` and `tools/` for the implementation.*
