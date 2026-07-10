"""
map_dependencies tool — trace dependency chains, detect cycles, surface risks.

Graph built from dependency_map.json (or sample_dependencies.json for local dev).
Each edge: { source_item_id, target_id, type, external_team, external_eta }

Types:
  - blocks: hard dependency (must complete before source can start)
  - soft: beneficial ordering but not blocking
  - external: external team dependency

Risk flags:
  - external_no_eta: external dependency with eta == None or "TBD"
  - long_chain: dependency chain depth > 3
  - cycle_detected: circular dependency

Critical path: the longest dependency chain through the requested item set.
"""

from collections import defaultdict
from typing import Any


def _build_graph(dep_map: list[dict]) -> dict[str, list[dict]]:
    """Build adjacency: item_id -> list of dependency edges."""
    graph: dict[str, list[dict]] = defaultdict(list)
    for edge in dep_map:
        src = edge.get("source_item_id") or edge.get("item_id", "")
        tgt = edge.get("target_item_id") or edge.get("target_id", "")
        if src and tgt:
            graph[src].append({
                "target_id": tgt,
                "type": edge.get("dependency_type") or edge.get("type", "blocks"),
                "external_team": edge.get("external_team"),
                "external_eta": edge.get("external_eta"),
            })
    return graph


def _detect_cycle(graph: dict[str, list[dict]], start: str) -> list[str] | None:
    """DFS cycle detection from start node. Returns the cycle path if found, else None."""
    visited: set[str] = set()
    path: list[str] = []
    path_set: set[str] = set()

    def dfs(node: str) -> list[str] | None:
        if node in path_set:
            cycle_start = path.index(node)
            return path[cycle_start:] + [node]
        if node in visited:
            return None
        visited.add(node)
        path.append(node)
        path_set.add(node)
        for edge in graph.get(node, []):
            result = dfs(edge["target_id"])
            if result:
                return result
        path.pop()
        path_set.discard(node)
        return None

    return dfs(start)


def _trace_chain(
    graph: dict[str, list[dict]],
    item_id: str,
    max_depth: int,
    visited: set[str] | None = None,
    depth: int = 0,
) -> dict[str, Any]:
    """Recursively trace dependency chain up to max_depth."""
    if visited is None:
        visited = set()

    deps = []
    for edge in graph.get(item_id, []):
        tgt = edge["target_id"]
        dep_entry: dict[str, Any] = {
            "target_id": tgt,
            "type": edge["type"],
            "depth": depth + 1,
        }
        if edge["type"] == "external":
            dep_entry["external_team"] = edge.get("external_team")
            dep_entry["external_eta"] = edge.get("external_eta")

        # Risk flags per edge
        risk_flags = []
        if edge["type"] == "external":
            eta = edge.get("external_eta")
            if not eta or eta == "TBD":
                risk_flags.append("external_no_eta")
        dep_entry["risk_flags"] = risk_flags

        # Recurse (avoid infinite loops by tracking visited in this branch)
        if depth + 1 < max_depth and tgt not in visited:
            visited_branch = visited | {item_id}
            transitive = _trace_chain(graph, tgt, max_depth, visited_branch, depth + 1)
            dep_entry["transitive_deps"] = transitive.get("dependencies", [])
        else:
            dep_entry["transitive_deps"] = []

        deps.append(dep_entry)

    return {"item_id": item_id, "dependencies": deps}


def _chain_depth(dep_entry: dict, graph: dict[str, list[dict]], visited: set[str] | None = None) -> int:
    """Compute the depth of the deepest chain through an item."""
    if visited is None:
        visited = set()
    max_d = 0
    item_id = dep_entry.get("item_id") or dep_entry.get("target_id", "")
    for edge in graph.get(item_id, []):
        tgt = edge["target_id"]
        if tgt in visited:
            continue
        sub = _chain_depth({"item_id": tgt}, graph, visited | {item_id})
        max_d = max(max_d, 1 + sub)
    return max_d


def _find_critical_path(item_ids: list[str], graph: dict[str, list[dict]]) -> list[str]:
    """Find the longest dependency chain touching the requested items."""
    best_path: list[str] = []

    def dfs(node: str, path: list[str], in_set: set[str]) -> None:
        nonlocal best_path
        if len(path) > len(best_path):
            best_path = list(path)
        for edge in graph.get(node, []):
            tgt = edge["target_id"]
            if tgt not in path:  # avoid cycle
                dfs(tgt, path + [tgt], in_set)

    item_set = set(item_ids)
    for start in item_ids:
        dfs(start, [start], item_set)

    return best_path


def map_dependencies_impl(
    dep_map: list[dict],
    item_ids: list[str],
    max_depth: int = 3,
    include_soft: bool = True,
) -> dict[str, Any]:

    graph = _build_graph(dep_map)

    # Filter out soft edges if not included
    if not include_soft:
        filtered_graph: dict[str, list[dict]] = {}
        for src, edges in graph.items():
            filtered_graph[src] = [e for e in edges if e["type"] != "soft"]
        graph = filtered_graph

    results = []
    all_risk_flags = []
    cycles_found = []

    for iid in item_ids:
        # Cycle detection
        cycle = _detect_cycle(graph, iid)
        cycle_flag = None
        if cycle:
            cycle_str = " -> ".join(cycle)
            if cycle_str not in cycles_found:
                cycles_found.append(cycle_str)
            cycle_flag = {"detected": True, "path": cycle}

        chain = _trace_chain(graph, iid, max_depth)

        # Flatten all risk flags from chain
        item_risks = []
        depth = _chain_depth({"item_id": iid}, graph)
        if depth > 3:
            item_risks.append({
                "risk_type": "long_chain",
                "detail": f"Dependency chain depth {depth} > 3 for {iid}",
            })
        if cycle_flag:
            item_risks.append({
                "risk_type": "cycle_detected",
                "cycle_path": cycle_flag["path"],
                "detail": f"Circular dependency detected involving {iid}",
            })

        def _collect_risks(deps: list[dict]) -> None:
            for dep in deps:
                for rf in dep.get("risk_flags", []):
                    item_risks.append({
                        "risk_type": rf,
                        "dependency_id": dep["target_id"],
                        "detail": (
                            f"External dependency {dep['target_id']} has no ETA "
                            f"(team: {dep.get('external_team', 'unknown')})"
                        ),
                    })
                _collect_risks(dep.get("transitive_deps", []))

        _collect_risks(chain.get("dependencies", []))
        all_risk_flags.extend(item_risks)

        results.append({
            "item_id": iid,
            "direct_deps": chain.get("dependencies", []),
            "chain_depth": depth,
            "cycle": cycle_flag,
            "item_risks": item_risks,
        })

    critical_path = _find_critical_path(item_ids, graph)

    return {
        "queried_items": item_ids,
        "max_depth": max_depth,
        "include_soft_dependencies": include_soft,
        "results": results,
        "cycles_detected": cycles_found,
        "critical_path": {
            "path": critical_path,
            "length": len(critical_path),
            "description": (
                "Longest dependency chain through the queried items. "
                "Items on this path are highest risk for sprint slippage."
            ),
        },
        "risk_summary": {
            "total_risks": len(all_risk_flags),
            "risk_types": list({r["risk_type"] for r in all_risk_flags}),
        },
    }
