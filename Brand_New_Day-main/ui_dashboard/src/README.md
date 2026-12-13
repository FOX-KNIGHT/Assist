# `ui_dashboard/src/` — file map

Full context, the port warning, the design system and the upgrade notes are in
[`../README.md`](../README.md). This is the index.

```
main.tsx                  10    mount
App.tsx                 1211    the shell, state, and every fetch
index.css / App.css       —     Clinical Precision Matrix design tokens (see ../DESIGN.md)
assets/                   —     static assets
```

## `lib/` — the logic worth testing

| File | Lines | What it owns |
|---|---|---|
| `types.ts` | 116 | Every shape the backend can send. **Optional-or-nullable throughout** — `fps: number \| null` is `null` until the first telemetry frame, never `0` |
| `telemetry.ts` | 397 | The `/ws/telemetry` client: connect, backoff, parse, link state |
| `telemetry.test.ts` | 307 | 21 vitest cases over the above. **They pass, and CI does not run them** |
| `status.ts` | 128 | The status spine's precedence function. A pure function, not JSX conditionals |
| `api.ts` | 64 | `apiFetch` — centralised Bearer auth, so no call site can forget it again (BUG-37) |
| `caregiverActions.ts` | 42 | Emergency dispatch, end trip, memory cleanup |
| `format.ts` | 48 | `fmtAgo`, `truncate`, and the em dash for anything unreported |
| `cx.ts` | 5 | classname join |

## `hooks/`

| File | Lines | What it owns |
|---|---|---|
| `useTelemetry.ts` | 97 | The `/ws/telemetry` subscription and its lifecycle |

## `components/`

| File | Lines | What it renders |
|---|---|---|
| `StatusSpine.tsx` | 94 | The one sentence read from across the room |
| `Overlays.tsx` | 254 | Detection boxes and hazard colours over the video feed |
| `Icon.tsx` | 180 | The icon set |
| `primitives.tsx` | 176 | Card, Row, Metric and friends |
| `VisionFeed.tsx` | 155 | The live annotated frame |
| `CaregiverControls.tsx` | 144 | The three emergency actions |
| `FaceCard.tsx` | 137 | Face match state, enrol/approve |
| `VitalsCard.tsx` | 99 | fps, latency, battery, threats, cognitive load |
| `AuthGate.tsx` | 79 | Key entry, `sessionStorage` |
| `HonestyBar.tsx` | 76 | What the system currently **cannot** do |
| `ReasoningTrail.tsx` | 73 | The XAI decision log from Rust |
| `MemoryCard.tsx` | 69 | RAG state |
| `TopBar.tsx` | 66 | Link state, engine address |
| `AgentsCard.tsx` | 57 | Per-agent status |
| `DebriefLists.tsx` | 37 | Post-trip summary |

---

## The two conventions to preserve

**Nothing is seeded.** The UI renders an em dash for anything it has not actually been told. A
placeholder that looks like a real reading is the one thing this dashboard must never do —
`types.ts` says so in its own header.

**Precedence lives in `status.ts`, not in JSX.** One `SpineState{tone, icon, heading, sub}` computed
from everything the dashboard knows, worst first: a rejected link → a critical governance/ADL alert
→ a live collision flag → a lost link → a governance warning → a caregiver hold → nominal.
**"Unknown" is a real state and is never dressed as calm.**
