# `ui_dashboard/` — the engineer's live view

React 19 + TypeScript + Vite. A monitoring instrument for the person debugging the system, not a
product surface for the caregiver — that is [`../admin_panel/`](../admin_panel/) (web) and
[`../../admin_app/`](../../admin_app/) (Flutter).

```bash
npm ci
npm run dev        # :3000 — but see the port warning below
npx tsc -b         # the real CI gate
npm run lint       # oxlint
npm test           # 21 vitest cases — NOT run by CI
npm run build      # tsc -b && vite build
```

Set `ui_dashboard/.env`:

```
VITE_DASHBOARD_API_KEY=<the same value as the engine's DASHBOARD_API_KEY>
VITE_API_BASE=http://127.0.0.1:8000      # optional, this is the default
```

Without a key the dashboard shows `AuthGate`, which accepts one pasted at runtime and keeps it in
**`sessionStorage`** so it dies with the tab rather than persisting on a shared machine.

---

## ⚠ The port is not guaranteed (BOOT-05)

`vite.config.ts` pins 3000 but sets `strictPort: false`. With 3000 already taken, vite prints
`Port 3000 is in use, trying another one...` and serves **:3001** — which is not in `main.py`'s CORS
allowlist (3000 and 5173 only). The dashboard then **loads, renders, and has every API call rejected
by the browser's preflight before it reaches FastAPI**: alive, blank, and no error anywhere on the
laptop.

`Boot-System.bat` warns when :3000 is already LISTENING. The real fix is a decision someone should
make: either `strictPort: true` (fail loudly) or add :3001 to the allowlist.

The dashboard window is deliberately **not** redirected to a log file — vite's first three lines are
the only place the real port appears. `logs/dashboard.log` on disk is a stale artefact of an older
launcher.

---

## Structure

```
src/
├── main.tsx                 10 lines — mount
├── App.tsx                  1211 lines — the shell, state, and every fetch
├── index.css  App.css       the Clinical Precision Matrix design tokens (see DESIGN.md)
├── hooks/useTelemetry.ts    the /ws/telemetry subscription and its lifecycle
├── lib/
│   ├── types.ts             every shape the backend can send. Optional-or-nullable throughout
│   ├── telemetry.ts         WebSocket client: connect, backoff, parse, link state
│   ├── telemetry.test.ts    21 vitest cases over the above
│   ├── status.ts            the status spine's precedence function
│   ├── api.ts               apiFetch — centralised Bearer auth
│   ├── caregiverActions.ts  the three emergency actions
│   ├── format.ts            fmtAgo, truncate, em-dash-for-absent
│   └── cx.ts                classname join
└── components/
    ├── StatusSpine.tsx      the one sentence read from across the room
    ├── TopBar.tsx           link state, engine address
    ├── AuthGate.tsx         key entry, sessionStorage
    ├── VisionFeed.tsx       the live annotated frame
    ├── Overlays.tsx         detection boxes and hazard colours over the feed
    ├── VitalsCard.tsx       fps, latency, battery, threats, cognitive load
    ├── AgentsCard.tsx       per-agent status
    ├── ReasoningTrail.tsx   the XAI decision log
    ├── MemoryCard.tsx       RAG state
    ├── FaceCard.tsx         face match state and the enrol/approve controls
    ├── DebriefLists.tsx     post-trip summary
    ├── CaregiverControls.tsx emergency dispatch, end trip, memory cleanup
    ├── HonestyBar.tsx       what the system is NOT currently able to do
    ├── Icon.tsx             the icon set
    └── primitives.tsx       Card, Row, Metric, etc.
```

`DESIGN.md` carries the full design system: the *Clinical Precision Matrix* palette (a near-black
`#0D131C` ground with layered surface containers, a cyan primary, a green tertiary, an amber
secondary and a red error), plus type and spacing rules.

---

## Two conventions that are load-bearing

**Nothing is seeded.** `types.ts` makes everything the backend can omit optional or nullable, and
the UI renders an em dash for anything it has not actually been told. A placeholder that looks like
a real reading is the one thing this dashboard must never do. `fps: number | null` is `null` until
the first telemetry frame arrives — never `0`.

**The status spine is a pure function, not a pile of JSX conditionals.** `lib/status.ts` computes
one `SpineState{tone, icon, heading, sub}` from everything the dashboard knows, in a fixed
precedence order, worst first: a rejected link → a critical governance/ADL alert → a live collision
flag → a lost link → a governance warning → a caregiver hold → nominal. **"Unknown" is a real state
and is never dressed as calm** — a dashboard that has heard nothing must say so.

**Auth is centralised in `apiFetch`.** Every one of the five `fetch()` calls in `App.tsx` previously
sent no `Authorization` header and the telemetry WebSocket carried no token, while `main.py` guards
every REST route with `Depends(verify_api_key)` and closes both WS routes with
`WS_1008_POLICY_VIOLATION` — so the dashboard could not successfully call the backend at all
(BUG-37). One helper now, so no call site can forget again.

---

## The Honesty Bar

`HonestyBar.tsx` renders what the system currently *cannot* do — offline VLM weights, a missing
depth model, `derived: true` intrinsics, a stale fix. Its data comes from `/api/honesty_status`.

Note its sibling caveat: the feature counts in `features.json` come from `scan_features.py`, which
greps `# Feature N:` comments. **That proves a comment exists, not that a feature works.** Verify
manually before showing a number to anyone.

---

## Testing

`src/lib/telemetry.test.ts` has 21 vitest cases covering the WebSocket lifecycle: connect, message
parse, reconnect backoff, link-state transitions, and absent-field handling.

**They all pass, and nothing in CI would notice if they stopped.** `.github/workflows/ci.yml`'s
`test-ui` job runs `tsc -b`, `oxlint` and `npm run build` — but not `npm test`. That is a real gap
and a one-line fix.

---

## Dependencies

Runtime: `react` ^19.2.8, `react-dom` ^19.2.8 — that is the entire dependency list. No UI framework,
no chart library, no state manager. Everything is hand-built against the design tokens.

Dev: `vite` ^8, `typescript` ~6.0, `@vitejs/plugin-react` ^6, `oxlint` ^1.75, `vitest` ^3.2,
`@types/*`.

`.oxlintrc.json` currently runs without type-aware rules; enabling them needs `oxlint-tsgolint`.

---

## Upgrade notes

- **Draw detection boxes here, not on the server.** `gpu_detector.DRAW_DETECTION_BOXES` currently
  costs a full JPEG decode → draw → re-encode per frame (~2–4 ms plus quality loss) purely so this
  feed can show boxes. `Overlays.tsx` already positions boxes over the feed — send the detection
  list over the WebSocket and drop the server-side re-encode entirely. Free milliseconds and free
  image quality, and it is the cheapest item on the whole latency list.
- **Add `npm test` to the `test-ui` CI job.**
- **Decide the port question** (`strictPort: true`, or add 3001 to the CORS allowlist). Either is
  fine; the current state is the one that fails invisibly.
- **Consider MSE or WebCodecs for the video feed** instead of per-frame JPEG over the WebSocket, if
  the feed ever needs to be higher resolution than it is now.
- **Surface frame *age*, not just latency.** The dashboard shows `latency`; the number that actually
  matters, and the one that climbed to 6.8 s in the open backlog issue, is how old the frame being
  processed is. `main.py` already computes it.
