# `graphify-out/` — knowledge-graph index of this checkout

Generated output from the `graphify` skill, built **2026-08-31** over the whole combined corpus.

| File | What it is |
|---|---|
| `GRAPH_REPORT.md` | The human-readable report: corpus check, summary, community hubs, extraction quality |
| `graph.json` | The graph itself — nodes, edges, communities |
| `graph.html` | An interactive browser view of the same graph |
| `manifest.json` | Per-file `mtime`, `ast_hash` and `semantic_hash`, used for incremental re-indexing |
| `cost.json` | Token cost of the build |
| `cache/ast/`, `cache/semantic/` | Per-file caches so an unchanged file is never re-analysed |

## What it found

```
215 files · ~268,856 words
3008 nodes · 4857 edges · 254 communities (164 shown, 81 thin omitted)
96% EXTRACTED · 4% INFERRED · 0% AMBIGUOUS   (186 inferred edges, avg confidence 0.91)
451,246 input tokens · 0 output
```

Community hubs it identified, which is a fair map of the system's real seams:

> Session Header & Intrinsics · Face Recognition Sidecar · Phone Latency & Brightness Tests ·
> Phone Bridge Clock Tests · Audio DSP Processor · Orchestrator API Routes · Scene Perception ·
> Navigation & Routing · Flutter Capture UI · Vision Source Exclusivity · Android Capture Service ·
> Android Session Header Builder · Dashboard Telemetry Client · Phone Guidance Audio Playback ·
> Phone Mic Voice Commands · Phone Bridge Republisher · C++ Voice Guidance · Spatial Audio & TTS ·
> RAG Memory Orchestrator · Wire Protocol Framing · WebSocket Connection Manager ·
> HRTF Spatialization Tests · C++ Hybrid Vision Engine · VLM Scene Description · Critical Path Tests ·
> Camera Intrinsics Tests · GPS Decoding Tests · Cross-Repo Wire Tests

## Using it

Open `graph.html` in a browser to explore, or invoke `/graphify` with a question — when this
directory exists, a question about the codebase is treated as a graph query first.

## Staleness

**It is dated 2026-08-31 and the source has moved since.** `manifest.json` carries each file's
mtime and hashes, so a re-run only re-analyses what changed. Re-run before trusting it as a map of
current structure; treat what is here as a snapshot, and the source as the truth.

This is generated output. It is safe to delete — it will be rebuilt — and nothing at runtime reads it.
