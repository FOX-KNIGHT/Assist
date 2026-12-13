# `python_engine/scenarios/` — the routing graph

One file: **`indoor_layout.json`**, the environment graph `RoutingEngine` loads at construction
(`RoutingEngine(layout_file="scenarios/indoor_layout.json")`).

## Format

```json
{
  "nodes": [
    {"id": "front_door", "type": "entrance", "lat": 28.6139, "lon": 77.2090}
  ],
  "edges": [
    {"source": "front_door", "target": "hallway_start",
     "time_cost": 5, "danger_cost": 1, "unfamiliarity_cost": 1,
     "instruction": "Enter the front door to the hallway start."}
  ]
}
```

**Nodes** — `id` (snake_case; `RoutingEngine._normalize_node()` maps spoken names like
"living room" onto it), `type` (`entrance` / `corridor` / `room` / `stairs`), and a real
`lat` / `lon` so `_map_match()` can snap a GNSS fix onto the graph.

**Edges** — directed `source` → `target`, plus **three independent costs** and a human
`instruction` string.

## Why three costs

`RoutingEngine.get_route(..., objective=...)` weights them differently:

| Objective | Weighting |
|---|---|
| `SAFEST` (default) | `danger_cost` dominates — the longer, calmer corridor wins over the shortcut past the stairwell |
| shortest | `time_cost` dominates |
| familiarity-aware | `unfamiliarity_cost` participates, and `progressive_independence_mode()` says *less* on a route the user already knows |

A single scalar edge weight cannot express "this way is quicker but crosses the stairwell landing",
which is exactly the trade-off a blind pedestrian needs stated. Keep them separate.

`instruction` is what `semantic_landmark_route()` narrates. It is prose, not a template, because the
speech layer cannot say numbers (`speech_composer.assert_speakable()` rejects digits) — so an edge
description has to be landmark-relative from the start.

## Current contents

10 nodes, 9 edges: a small residential floor plan (front door, three hallway segments, kitchen,
living room, bedroom, bathroom, stairwell) around New Delhi coordinates, plus one outlier
`hostel_room` node at 20.2478, 85.8011.

This is **sample data**, sized for tests and demos. It is not a survey of any real building.

## Adding a floor plan

Either edit this file, or load one at runtime:

```python
rag.load_floor_plan("my_building", floor_plan_data)     # indexes it for OCR localisation too
```

`RAGOrchestrator.localize_via_ocr(ocr_text, building_name)` then matches read signage
("Room 214", "Ward B") against the indexed plan to place the user without GNSS — which is the point
of loading a plan indoors.

## Upgrade notes

- **Import real OSM / IndoorGML data** rather than hand-authoring nodes. `osmnx` gives you a
  walkable street graph with real geometry in a few lines, and OSM's `highway=footway`,
  `crossing`, `kerb`, `tactile_paving` and `incline` tags map directly onto `danger_cost`.
- **Derive `danger_cost` from data**, not by hand: crossing type, kerb presence, traffic volume,
  lighting. Hand-assigned integers do not scale past one floor plan.
- **Add edge geometry**, not just endpoints. A straight line between two lat/lon points is a poor
  model of a corridor with a dogleg, and `_map_match()` accuracy is bounded by it.
