# 07 — Implementation Plan
**BlindAssistant — Doc set v2.1 — 2026-08-15 (verification pass 2)**

> Read `01_HACKATHON_STRATEGY.md` §0 first for what changed since v2.0. This file tracks phased,
> actionable work only — the defect register lives in `01_HACKATHON_STRATEGY.md` §1.

## Phase 0 — Verification (mostly complete as of this pass)

| Task | v2.0 status | Status now |
|---|---|---|
| P0-R1: Compile/test all five toolchains | Not run: Rust, Julia, MSVC/C++ | **Rust: done** (`cargo test`, `cargo build --release` both pass — required pinning 5 crates for the sandbox's rustc 1.75, documented in `03_TRD.md` §5 debt #8). **C++: done for the Linux/CMake target** (`03_TRD.md` §6) — found and fixed two compile-blocking bugs in the process (BUG-45, BUG-46). **Still not run: Julia** (no toolchain reachable from this sandbox — verified by careful manual read instead) **and native MSVC/SAPI** (fundamentally requires Windows). |
| P0-R2: Fix README overclaims (Deep SORT, etc.) | Done in v2.0 | Re-verified accurate. One additional overclaim found this pass in the dashboard's own source (not the README) — BUG-47, fixed. |

**Remaining in this phase:** get access to a Julia toolchain and a Windows/MSVC+OpenCV
environment at least once, even outside this review process, to close the last two verification
gaps. Nothing found this pass suggests either is broken — this is a genuine "unknown," not a
suspected problem, and should be described that way to judges (`01_HACKATHON_STRATEGY.md` §5).

## Phase 1 — Quick, low-risk fixes

| Task | Status |
|---|---|
| P1-3: Audible announcement when YOLO permanently falls back to HOG/Haar-only after a `forward()` exception | **Still pending.** Scoped: a short spoken notice via the existing `VoiceGuidance` path, triggered once when `m_yoloLoaded` flips to `false`, plus optionally a periodic retry rather than a permanent one-way flip. Good first task for an agent — self-contained to `HybridVisionEngine.cpp`. |
| P1-5: Dashboard log terminal `aria-live="assertive"` → `"polite"` | **Done this pass.** |
| P1-6: Prune `requirements.txt` to match actual (guarded vs. unguarded) imports | **Still pending** — see `03_TRD.md` debt #2 for the specific discrepancy found this pass (`transformers` unguarded in `audio.py`). Low risk, mechanical. |
| New — guard `pyaudio` import (BUG-43) | **Done this pass.** Wasn't on the v2.0 list; found via a live dependency-install reproduction this pass. |
| New — decouple Rust heartbeat from dev-only mock gate (BUG-44) | **Done this pass.** The single highest-value fix in this doc set — see `01_HACKATHON_STRATEGY.md` §2 for the full trace. |
| New — headless telemetry payload (BUG-42) | **Done this pass.** |
| New — Linux model-path separators (BUG-46) | **Done this pass.** |
| New — dashboard Deep-SORT string (BUG-47) | **Done this pass.** |
| New — unify Rust-side SOS number lookup (BUG-48) | **Done this pass.** |
| New — chromadb telemetry latency/privacy | **Done this pass.** |

## Phase 2 — Cross-platform hardening

| Task | Status |
|---|---|
| P2-2: Validate/repair `CMakeLists.txt` for the Linux/ARM target | **Done this pass** — validated by actually building with it, not just reading it; this is what surfaced BUG-45 and BUG-46 in the first place. |
| P2-3: Fix SAPI's naive wide-to-narrow string conversion (non-ASCII mangling) | **Still pending.** Windows-only, low priority until multi-language TTS work targets the Windows build specifically — see `03_TRD.md` §1.1. |
| P2-4: Same as P1-3 above (some overlap in the original numbering — treat as one task) | See P1-3. |
| New — Linux sonar/earcon fallback reliability | **Flagged, not yet fixed.** `VoiceGuidance.cpp`'s Linux sonar-warning fallback shells out to the `beep` command, which requires a PC-speaker kernel module most ARM SBCs (including a bare Raspberry Pi) don't have — likely a silent no-op on real H1-tier hardware. Worth swapping for `aplay`/`sox`-generated tone before on-device testing (Phase 3). Not fixed this pass; flagged here so it isn't lost. |

## Phase 3 — On-device hardware bring-up (H1 tier)
Not started as code, but now unblocked by Phase 0/2 fixes above — the two bugs that would have
silently broken this tier (BUG-42, BUG-46) are fixed and rebuild-verified, but neither has been
run on an actual physical board yet. Concrete next steps:
1. Flash a Raspberry Pi 4/5 or Jetson Orin Nano, build `BlindAssistant_Headless` on-device (or
   cross-compile), confirm the fixed model-path resolution actually finds real models on the
   real filesystem layout of that board.
2. Confirm `espeak-ng` is installed and the Linux TTS fallback path in `VoiceGuidance.cpp`
   produces audible speech on real hardware, not just "doesn't crash" (the sonar-fallback issue
   above is exactly the kind of thing that only shows up here).
3. Measure end-to-end detection-to-alert latency on real ARM CPU (NFR-1 in `02_PRD.md` is
   currently unmeasured on-device, only on desktop-class hardware).
4. Wire a real camera (USB or `libcamera`) and confirm the DNN backend selection
   (`DNN_BACKEND_OPENCV` + `DNN_TARGET_CPU` on Linux/ARM) hits an acceptable frame rate; if not,
   INT8 quantization of the YOLO11s ONNX model is the next lever (see
   `01_HACKATHON_STRATEGY.md` §4.4).

## Phase 4 — Hardware tiers H2/H3
See `01_HACKATHON_STRATEGY.md` §4.2–4.3 for the full sensor roadmap (IMU, GPS, sonar, EEG,
Braille output). Not started; sequenced after Phase 3 validates the core loop on real hardware.

---

## Using this doc set with an AI coding agent (read this before delegating work)

This project has been through several review passes, each producing its own markdown doc set,
sometimes leading an agent (Antigravity or similar) to give inconsistent results between prompts.
This section exists specifically to prevent a repeat of that.

**1. Source code is ground truth. This doc set is a map, not the territory.** If anything here
ever disagrees with what's actually in the repo, trust the code and treat the doc as stale —
don't silently "reconcile" by editing the code to match a doc that turns out to be wrong.

**2. Work one numbered task at a time, from this file.** Pick a single row from Phase 1, 2, or 3
above, state which one you're doing, make the change, run the relevant verification command from
`03_TRD.md` §6, and stop. Don't let an agent silently expand scope to "while I'm in here" nearby
changes — that's exactly the pattern that produces different results on different runs, because
"nearby" is underspecified and gets interpreted differently each time.

**3. Don't ask an agent to re-derive the defect list.** It's already here, verified, with file
and line-level detail (`01_HACKATHON_STRATEGY.md` §1, `03_TRD.md` throughout). An agent
re-scanning from scratch each session is the single biggest source of inconsistent output between
runs — it'll phrase the same 48 things differently each time, or miss the ones that require
actually running a build (like BUG-45) rather than reading. Point it at this doc set instead of
asking it to "review the codebase" cold.

**4. When you re-run a review pass (including asking Claude again later):** upload the repo as it
currently stands, including this `docs/` folder. A reviewer that sees the existing verified state
should extend and correct it, not regenerate a contradictory version from a blank slate — that's
what produced doc sprawl before (14 files at the repo root from earlier passes, several
overlapping with this `docs/` set). If you want a completely fresh, from-scratch review with no
priors, say so explicitly; otherwise, "verify and extend what's here" is almost always the more
useful ask, and produces a doc set an agent can actually rely on turn over turn.

**5. Prefer small, verifiable diffs over large rewrites**, especially for the safety-critical
tiers (C++ vision, Rust governance). BUG-44's fix in this pass is a good model for the right
grain size: one clearly-scoped architectural problem, traced fully, fixed, and re-verified with
a real test run — not a broad "improve the governance layer" pass.

**6. Every fix in this doc set was verified, not just described.** Where a claim says "fixed and
rebuild-verified" or "cargo test reconfirmed," that means the command was actually run against
the actual change during this pass — not inferred from reading the diff. Hold any future change
to the same bar: a fix isn't done until its test suite (or, for something untestable like the
C++ core, an actual build) has been re-run against it.
