# `docs/` — the documentation set

> ## Where to start now
>
> **For the whole system in one place — every folder, model, agent, algorithm and function, what
> state each is in, and the full upgrade plan — read
> [`../../PROJECT_MASTER_README.md`](../../PROJECT_MASTER_README.md).** Each source folder also has
> its own `README.md` describing everything in it.
>
> This directory remains the **engineering** doc set and the **judge-facing** explanation set, both
> of which go deeper than a README on their own subjects. Two caveats before reading:
>
> - **The `01`–`07` set is the 2026-08-15 v2.1 pass.** `../CLAUDE.md`'s boot-layer findings
>   (BOOT-01…07), the 2026-09-01 GPU/latency pass and the 2026-09-02 face/voice/admin passes are all
>   **newer than anything in here**.
> - **The verification table at the bottom of this file is stale.** It reports "47 passed,
>   2 skipped" from a Linux sandbox with most optional dependencies absent. The last documented full
>   run on the real machine was **587 passed / 1 skipped**. Where a count here disagrees with
>   `../CLAUDE.md` or the master README, the newer figure is the one to quote.
>
> `FEATURE_VERIFICATION_REPORT.md` is still the authoritative per-feature answer, and it outranks
> `../features.json`, which is a comment grep and says so about itself.

---

## Documentation Set v2.1 (verification pass 2)

Originally written 2026-08-15 after a full-codebase scan (v2.0). Updated the same day after a
second pass that actually compiled and ran everything a sandbox could reach — Rust, the C++ core
on Linux, and the full Python and TypeScript suites — rather than re-reading source and
re-asserting the same claims. That pass found and fixed seven new defects (BUG-42 through
BUG-48), the most significant being an architectural gap where the Rust governance heartbeat was
unreachable in the documented boot sequence. Full account: `01_HACKATHON_STRATEGY.md` §0.

Every claim in these seven documents was verified against source, and where a toolchain could
actually be run, its real output is quoted rather than paraphrased (`03_TRD.md` §6). Where a
prior document asserted a capability that does not exist, these say so.

| # | Document | Read it for |
|---|----------|-------------|
| 01 | [Hackathon Strategy](./01_HACKATHON_STRATEGY.md) | The complete 48-defect register, what changed since v2.0, the hardware plan, and the demo run of show |
| 02 | [PRD](./02_PRD.md) | Problem, users, principles, functional requirements with honest status |
| 03 | [TRD](./03_TRD.md) | Verified stack, architecture, IPC contracts, failure modes, technical debt |
| 04 | [App Flow](./04_APP_FLOW.md) | Boot, walking loop, emergency, caregiver, and the degradation ladder |
| 05 | [UI/UX Brief](./05_UI_UX_BRIEF.md) | The audio-first interface, the priority ladder, dashboard design, open questions |
| 06 | [Backend Schema](./06_BACKEND_SCHEMA.md) | Authoritative message contracts for every process boundary |
| 07 | [Implementation Plan](./07_IMPLEMENTATION_PLAN.md) | Phased plan from here, the critical path, and — new this pass — explicit guidance on using this doc set with an AI coding agent without getting inconsistent results between runs |

## The `project_explanation/` set (2026-09-02) — start here for anything judge-facing

A separate, newer set written to explain the system to a reader from outside it: a judge, a
non-technical stakeholder, or someone joining the project. It does not supersede `01`–`07` above,
which remain the engineering documents; it sits beside them and answers different questions.

Every claim in it was checked against source or against a measurement taken on this machine, and
where something is built but not validated on hardware it says so in those words.

| Document | Read it for |
|---|---|
| [README](./project_explanation/README.md) | The whole project in plain language — problem, system, how it works |
| [Layman Explanation](./project_explanation/LAYMAN_EXPLANATION.md) | For a reader who knows nothing about AI, with one worked example |
| [System Architecture](./project_explanation/SYSTEM_ARCHITECTURE.md) | The eight processes, the frame pipeline, measured per-stage cost |
| [End-to-End Sequence](./project_explanation/END_TO_END_SEQUENCE.md) | One frame from camera to speaker, as Mermaid sequence diagrams |
| [Diagrams](./project_explanation/DIAGRAMS.md) | Every diagram in one place, plus an ASCII fallback for slides |
| [Data Flow](./project_explanation/DATA_FLOW.md) | The real ports, the wire protocol, and the traps around both |
| [Audio and Safety](./project_explanation/AUDIO_AND_SAFETY.md) | Why stale audio is dangerous, and how supersession actually works |
| [Face Recognition Flow](./project_explanation/FACE_RECOGNITION_FLOW.md) | Recognition, the 5 s dwell, the spoken registration dialogue |
| [**Complexity Analysis**](./project_explanation/COMPLEXITY_ANALYSIS.md) | **Time complexity of every model and algorithm, derived from the implementations** |
| [**Pitch & Training Plan**](./project_explanation/PITCH_AND_TRAINING_PLAN.md) | **The pitch in plain words, plus a costed plan for the one model worth training ourselves** |
| [Models and Team Contribution](./project_explanation/MODELS_AND_TEAM_CONTRIBUTION.md) | Which models are third-party, and what we actually engineered |
| [Proof of Original Engineering](./project_explanation/PROOF_OF_ORIGINAL_ENGINEERING.md) | The same question with file paths and live demonstrations |
| [Judge Q&A](./project_explanation/JUDGE_QA.md) | 26 likely questions, answered without overclaiming |
| [Demo Script](./project_explanation/DEMO_SCRIPT.md) | A live demonstration sequence, including the failure demos |
| [Verification Table](./project_explanation/VERIFICATION_TABLE.md) | What is proven, what is not, and what is blocked on a human |
| [Mock Data Audit](./project_explanation/MOCK_DATA_AUDIT.md) | Every mock/demo/test path, classified, and whether it can reach production |

**`COMPLEXITY_ANALYSIS.md` is the one to read if you want the short version of why this system is
fast**: almost the entire per-frame path is `O(1)` in scene complexity, because the two dominant
stages are fixed-size tensor evaluations. The single place that broke that rule — MOG2 foveation
at `O(Ctr · YOLO)`, where `Ctr` is unbounded on a moving camera — is also the worst latency defect
in the project's history, at 1.4 fps and 17 seconds of frame age.

## Relationship to the legacy `00`–`13` files in the repo root

Those remain as the historical audit trail across earlier review passes. They are **not**
maintained. Where they disagree with this set, this set is correct — in particular:

- `README.md` (root) claims a "7-Tier architecture", "76 implemented features" and Deep SORT
  tracking. There are **five** processes and no Deep SORT model. Correcting it is task **P0-R2**.
- `02_HACKATHON_READINESS_FLAWS.md`, `03_SIH_ENHANCEMENT_ROADMAP.md` and
  `04_HARDWARE_TRANSITION_PLAN.md` are superseded by `01_HACKATHON_STRATEGY.md`.
- `06`–`11` are superseded by `02`–`07` here; `13_EXECUTION_PLAN.md` by `07`.

## Trust order when documents disagree

```
source code  >  docs/  >  MVP_SCOPE.md  >  01_VERIFIED_TECH_STACK_AND_ARCHITECTURE.md  >  everything else
```

## Verification status (updated this pass — see `01_HACKATHON_STRATEGY.md` §0 for the full diff)

| Check | Result |
|-------|--------|
| `pytest -q` (python_engine) | ✅ 47 passed, 2 skipped (re-run live this pass; minor count difference from v2.0's 46/3 is an optional-dependency environment difference, not a regression) |
| `npx tsc -b` (ui_dashboard) | ✅ clean |
| `npm run lint` | ✅ clean |
| `npm run build` | ✅ builds |
| `cargo test` / `cargo build --release` | ✅ **run for the first time this pass** — 2/2 tests pass, release binary builds (required pinning 5 transitive crates for the sandbox's rustc 1.75 — see `03_TRD.md` §5 debt #8) |
| C++ core, Linux/CMake target | ✅ **run for the first time this pass** — found and fixed two compile-blocking bugs (BUG-45, BUG-46) that made this impossible to build as previously checked in |
| `julia test_physics.jl` | ⚠️ **still not run** — no Julia toolchain reachable from this sandbox |
| `msbuild BlindAssistant.sln` | ⚠️ **still not run** — MSVC/OpenCV fundamentally unavailable on Linux |

Task **P0-R1** is now mostly closed — only Julia and native MSVC remain unverified, and both are
genuine "haven't had the toolchain yet" gaps, not suspected problems. See
`07_IMPLEMENTATION_PLAN.md` Phase 0.
