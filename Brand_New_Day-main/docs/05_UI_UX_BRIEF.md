# 05 — UI/UX Brief
**BlindAssistant caregiver dashboard — Doc set v2.1 — 2026-08-15 (verification pass 2)**

> Scope: the React/TypeScript caregiver dashboard (`ui_dashboard/`). The primary *user* of the
> assistive device itself interacts almost entirely through audio (`VoiceGuidance.cpp`,
> `audio.py`'s spatial TTS) — this brief is about the secondary, sighted-caregiver-facing surface.

## 1. Design principles

**Restrained over decorative.** This dashboard is a monitoring instrument, not a marketing
surface — a single accent color against a dark, high-contrast field reads as more credible to
both a worried caregiver and a technical judge than a busy multi-color status-light aesthetic.
Resist the temptation to add color-coded flourish per data type; let hierarchy come from size,
weight, and position, not hue count.

**Honesty as a first-class UI element, not a disclaimer.** The honesty banner — an explicit
"what's real vs. simulated" disclosure rendered before any live telemetry — is a deliberate
product decision. A caregiver dashboard that quietly overstates what's being monitored is worse
than one that's upfront about a sensor still being a simulator. This is also, pragmatically, the
single best answer to a hackathon judge's hardest question (`01_HACKATHON_STRATEGY.md` §3.1) —
keep it prominent, don't bury it in a settings panel.

**Every string in this UI is a claim.** BUG-47 this pass was exactly this failure mode: a
hardcoded log line claiming "Deep-SORT tracker active" when no such model exists anywhere in the
codebase. The fix was one line, but the category of mistake is worth naming as a standing review
item — any static string describing system capability (not just the honesty banner itself) should
be checked against `03_TRD.md` §1 before merging.

**Urgency should be structural, not just loud.** Routine telemetry updates and genuinely urgent
governance/ADL alerts should look and *sound* (via `aria-live`) different from each other. Before
this pass, the log terminal announced every line — including routine info-level chatter — as
`assertive`, meaning a screen reader would interrupt itself constantly. Fixed to `polite`;
alerts that actually need to interrupt (SOS, throttle, ADL warnings) already have their own
broadcast path and were unaffected.

## 2. Accessibility requirements (non-negotiable, not aspirational)
- `aria-live="polite"` for routine telemetry and log content; reserve `assertive` for content that
  is genuinely time-critical and rare — a caregiver dashboard that cries wolf on every packet
  trains the user to ignore it, which defeats the point of an accessible alert region.
- `role="log"` on the scrolling terminal, `aria-atomic="false"` so only new content is announced,
  not the whole buffer re-read on every update.
- Color is never the only signal — status badges pair color with text/icon, given the caregiver
  persona may include low-vision users themselves.
- Keyboard navigability throughout; this is a monitoring tool that may be checked quickly and
  one-handed.

## 3. Key surfaces

### 3.1 Honesty banner
First thing rendered, above the fold, before telemetry populates. States clearly which
subsystems are live hardware/models versus simulators (EEG, currently — see
`01_HACKATHON_STRATEGY.md` §4.3) as of the moment it's rendered. This must stay accurate as
hardware tiers come online — a stale banner claiming something is simulated after it's been wired
to real hardware is the inverse of the problem it exists to prevent, and equally worth avoiding.

### 3.2 Telemetry grid
Live thermal, confidence, battery, privacy-mode, and (when available) GPS state, sourced from
`rust_heartbeat_loop`'s broadcast (previously interleaved with `zmq_hub_loop`'s mock-driven
broadcast in a way that made "is this number real" genuinely ambiguous — it no longer is, since
the safety-critical numbers now come from a single, real, always-on source).

### 3.3 Agent status panel
Shows the cognitive-agent states (temporal planner, symbiotic HITL, social dynamics) — this
panel's data currently still flows through the mock-sequence-driven side of `zmq_hub_loop`
(unchanged this pass, and fine — it's a demo/visualization surface, not a safety one). Worth a
small, low-priority visual distinction from the telemetry grid so a viewer doesn't conflate "demo
sequence" data with "always-real" telemetry data now that the two have genuinely different
reliability guarantees under the hood.

### 3.4 Governance alert banner
Renders distinctly from routine log lines when Rust dispatches `SOS_DISPATCH` or `THROTTLE` — see
`04_APP_FLOW.md` §3. This is the highest-value moment in a live demo; make sure it's visually
unmissable, not just another colored badge in the grid.

### 3.5 Log terminal
Scrolling event log, `aria-live="polite"` as of this pass. Reflects XAI reasoning entries — every
governance decision, ADL alert, and SOS dispatch should be traceable here in plain language, not
just as a raw event type.

## 4. Visual language
- Dark background, single primary accent (cyan/electric-blue family in the current build via
  `--primary-accent`), used sparingly for active states and the accent border on live-data cards.
- Monospace or near-monospace for the log terminal and telemetry values — reinforces the
  "instrument, not app" read.
- Avoid gradient-heavy or skeuomorphic status treatments; flat, high-contrast states age better
  and are easier to reason about under `prefers-reduced-motion` and low-vision viewing conditions.
- Original palette choices over default component-library defaults where the two would otherwise
  read as generic — this is a system worth a second look, not a templated admin panel.

## 5. What changed this pass (for a designer/reviewer diffing against v2.0)
- One hardcoded overclaim string fixed (BUG-47).
- Log terminal urgency semantics fixed (P1-5).
- No visual/layout changes — this pass was a correctness and accessibility-semantics pass, not a
  redesign. `npx tsc -b`, `oxlint`, and `vite build` all reconfirmed clean after both edits.
