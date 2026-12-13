# Feature & Connectivity Audit — 2026-08-23

Cross-references every subsystem you named (face recognition, Rust, Julia, Python, UI, mobile,
tools, systemd, the C++ core, OpenCV) against `master_feature_blueprint.md`'s 135 brainstormed
features, and checks that each subsystem is actually wired to the ones next to it rather than just
sitting there.

**Method, so you can trust the numbers below**: this codebase already has its own tooling for
exactly this question — `scan_features.py` (greps `Feature N:` comments into `features.json`) and
`python_engine/tests/test_blueprint_features.py` (158 tests asserting *behavior*, not just that a
comment exists — its own docstring says so explicitly). Both were run for real this pass, not
assumed. Everything below that goes beyond "does a test pass" — the chair-finder and ATM-skimmer
findings especially — came from reading the actual call sites, not from a test result.

---

## 1. The headline numbers

- **125 / 135** blueprint features have a code trace somewhere (`scan_features.py`, run fresh this
  pass). Of the 10 missing: all 10 are hardware line-items with no plausible software counterpart
  (a radar chip, a heart-rate monitor, shoe insoles, a hyperspectral sensor — nothing for code to
  do beyond consume a reading that would need a driver of its own).
- **All 115 of 115** *software* features (blueprint items 21–135) are referenced. Every one.
- **158 / 158** tests pass in the dedicated blueprint-behavior test file, and **344 / 344** in the
  full suite (19 skips, all hardware-gated — no mic/camera/phone-repo in a bare checkout).
- A **numbering drift** worth knowing about: `rust_governance/src/telemetry.rs` labels the Braille
  smartwatch output `"Feature 20"`. The blueprint you uploaded lists Braille as **#12**, and its
  actual #20 is UWB indoor-positioning anchors (unimplemented, correctly, since there's no anchor
  hardware). `scan_features.py` does exact-number matching, so it correctly reports #12 as
  "missing" — the code just filed it under the wrong number. Braille itself *is* implemented, as an
  explicitly-labeled mock (deep-scan pass, previous session — see `DEEP_SCAN_FINDINGS.md`).

**What "125/135 referenced" does and doesn't tell you**: presence, not quality. `scan_features.py`
says so in its own module docstring. Sections 3–4 below are where quality actually gets checked.

---

## 2. Subsystem connectivity — the specific list you asked about

| Subsystem | Wired to the rest? | Detail |
|---|---|---|
| **Rust** (`rust_governance/`) | Yes | TCP heartbeat :9000 ↔ Python, UDP fallback → :5558, HTTP → Python `/api/emergency_dispatch`. Builds/tests/clippy all clean (verified previous pass, unchanged this pass). |
| **Julia** (`julia_engine/`) | Yes | ZMQ REQ/REP :5555 ↔ Python. All 10 dispatch branches in `start_bridge()` call their target function with the correct signature (verified by hand, previous pass — this sandbox still can't execute Julia to confirm empirically). |
| **Python** (`python_engine/`) | Yes — the hub | Everything else connects through here. 344 tests passing. |
| **C++ core** (`BlindAssistant/`) | Yes, two real paths | Standalone `.exe` (own DirectShow capture + SAPI, talks directly to Rust/Julia) and `blind_vision.pyd` (loaded in-process by Python, feeds `manager.c_vision`). Both build clean on this sandbox's Linux path; previous pass verified with 150+ real frames through the actual `process_frame()` call. |
| **UI dashboard** (`ui_dashboard/`) | Yes | WebSocket :8000 → dashboard on :3000. `tsc`/`oxlint`/`vite build` all clean (previous pass). |
| **Mobile** (`mobile_app/` + `bridges/phone_bridge_process.py` + `vision_source.py`'s `PhoneBridgeSource`) | Yes, and better-built than I expected | Full chain: phone → USB/adb forward → `phone_bridge_process.py` (separate process, ZMQ PUB :5560) → `PhoneBridgeSource` (subscribes, decodes) → `main.py`'s frame pipeline when `VISION_SOURCE=phone_bridge`. Real protocol framing, real clock-offset correction for device/host time skew, two already-fixed real bugs in its history (BUG-50: CONFLATE silently drops multipart messages; BUG-52: ZMQ prefix-subscription matching bled `framemeta` into the `frame` topic). `mobile_app/README.md` is a complete, accurate, already-verified guide (tested end to end on a real Galaxy S23 FE). **This is the piece your last message asked me to make primary — see §5.** |
| **`face_recognition_service/`** | Yes, cleanly isolated on purpose | Separate process on :8001 (separate Python 3.13 venv — the README explains this is specifically to avoid an ABI conflict with the C++ pybind11 module in the main venv, a real constraint, not neglect). `main.py` has a real HTTP client calling `:8001/recognize` when person detections exist and `FACE_REC_ENABLED=1`, plus dashboard-facing proxy routes for gallery management. `Boot-System.bat` genuinely `start`s the process when the flag is set (checked the literal batch command, not just the echo line next to it). Privacy design is real: provisional enrollment requires caregiver approval before a name is ever spoken, and a matched-but-unapproved person gets "you've met this person before," never a name. |
| **`tools/`** | Partially — one file referenced in three docs doesn't exist | `phone_preflight.py` and `phone_viewer.py` are both real, working, well-documented. **`tools/latency.py` does not exist anywhere in this repository** — grepped for it directly, confirmed absent, yet it's referenced in `docs/progress.md`, `docs/implementation_plan.md`, and `CLAUDE.md` (the last one written before I ever touched this project). I'd carried this claim forward into my own `SETUP_GUIDE.md`/`DEEP_SCAN_FINDINGS.md` from the previous pass without independently checking the file existed — that's on me, and it's fixed in both docs as of this pass (§6). |
| **`systemd/` + Docker** | **No — this whole path is non-functional as shipped** | `systemd/blindassistant.service`'s entire mechanism is `ExecStart=docker-compose up -d`. `docker-compose.yml` references four Dockerfiles (`rust_governance/Dockerfile`, `julia_engine/Dockerfile`, `python_engine/Dockerfile`, `BlindAssistant/Dockerfile`). **None of the four exist** — grepped the whole repo for any file named `Dockerfile`, zero results. This is a different, previously-unaudited deployment path (a Linux edge-device target, distinct from the Windows dev-machine setup `SETUP_GUIDE.md` covers) that would fail immediately on `docker-compose up`. Worth knowing if you ever plan to deploy this way — I did not attempt to write the four Dockerfiles in this pass; flagging it is the "analyse" part of what you asked for, building them would be a separate, sizeable follow-up (and for `BlindAssistant/Dockerfile` specifically, I'd base it on the Linux headless build I already did by hand last pass, which is a real head start). |
| **OpenCV** (`opencv/`) | N/A — not a code dependency | Just `LICENSE.txt`/`LICENSE_FFMPEG.txt`/`README.md.txt` — a placeholder for where you drop your local OpenCV SDK install per `SETUP_GUIDE.md` §3, with license compliance files pre-populated. Nothing to wire. |

---

## 3. Representative deep-dives — not every one of 115 features, but enough to trust the pattern

Auditing all 115 software features to full depth isn't a one-session job. Instead: the project's
own 158-test behavioral suite covers a wide, deliberately-chosen slice (including several of the
hardest-sounding ones — workspace calendar orchestration, platoon/swarm walking, safe-haven
routing), and I hand-verified a sample skewed toward the *most implausible-sounding* items, on the
theory that if those hold up, the pattern generalizes. They mostly did — with two genuinely useful
exceptions:

**Real and solid** — Pharmaceutical Dosage Verification (#134, `perception.py::count_pills`): real
Hough-circle pill counting, confidence from radius consistency (real pills from one prescription
are similarly sized), and a safety-first failure direction — an ambiguous count says STOP, not
"probably fine." Multi-Objective Routing, Safe Haven Routing, Workspace Orchestration, Platoon
Mode, Landmark Routing: all real graph/geometry logic, all behaviorally tested, several with tests
specifically asserting an *honest* label when the system doesn't know something (`test_gps_origin
_is_map_matched`, `test_unlocatable_user_is_told_to_stand_still`, `test_unknown_location_is_admitted
_not_guessed`).

**Real logic, missing perception input — a distinct category from a mock.** Two features are wired
into the *real* per-frame pipeline (not dead code, not fed fake data — genuinely called with genuine
upstream detections) but the specific piece of perception their decision depends on was never built:

- **Chair/Seating Finder (#135)**: `chair_seating_finder()`'s distance-and-clock-bearing math is
  correct and it's fed real YOLO chair detections from `cpp_detections`. But nothing anywhere sets
  `occupied` on a detected chair — it defaults to `False` unconditionally
  (`main.py:836, "occupied": bool(d.get("occupied", False))`), so every chair the system sees is
  reported as empty, occupied or not. Not a fabricated chair (unlike last pass's LiDAR/EEG finding)
  — a real chair, with an assumption about it that's never actually checked.
- **Cyber-Physical Security / ATM skimmer detection (#127)**: `cyber_physical_security()` is called
  for real when `"atm"` or `"keypad"` appears in the scene description, and its logic is correct
  *given* input tags — but it checks for the literal strings `"abnormal_thickness"` and
  `"loose_parts"`, and nothing upstream in this codebase's vision pipeline generates those tags (no
  tamper-classifier exists). Wired, reachable, essentially never fires in practice.

Both would need a real classifier (chair occupancy; keypad tampering) to close — reasonable scope
for a future session, not something to guess a fix for in this one.

---

## 4. What this means for "is it all implemented"

Depends what the question is:
- **"Does the code acknowledge all 135 brainstormed features?"** — Yes, 125/135, and the 10 gaps
  are all hardware with no software angle.
- **"Does the software actually do what's described, not just claim to?"** — For the large majority
  yes, verified by a real, honest, purpose-built test suite plus this pass's spot checks. A specific
  known minority doesn't: some (LiDAR/EEG bridges, camera-swarm arbitration, multi-frame
  super-resolution) are explicitly-labeled approximations or mocks — already catalogued in
  `DEEP_SCAN_FINDINGS.md` from the previous pass, several already fixed there. Two more (chair
  occupancy, ATM tamper detection) are newly identified this pass: real decision logic waiting on
  perception that doesn't exist yet.
- **"Is every subsystem connected?"** — All of the ones you listed except one: the Docker/systemd
  Linux deployment path is disconnected from reality (§2), a genuinely new finding this pass.

None of this is a small codebase's worth of vaporware. It's a large, largely honest one, with a
short, specific, now-documented list of exactly where the honesty tooling itself found gaps.

---

## 5. Where "Continue" — laptop as monitor, phone as vision input — stands

Your previous message asked for this topology. This pass went deep on the audit the new blueprint
upload made the clear priority instead; the topology change is designed but not yet built:

- **Phone-as-vision is largely already real** (§2) — `VISION_SOURCE=phone_bridge` plus
  `phone_bridge_process.py` running is most of the way there today, and `mobile_app/README.md`
  already documents it well. What's missing for *your specific framing* is making it the
  documented-as-primary path rather than one of three options.
- **Laptop-as-monitor (a unified log view across all languages) doesn't exist yet.** I'd started
  designing it (tail Rust's and Julia's redirected stdout, Tee Python's own stdout — which already
  carries the C++ `.pyd`'s output for free, since it runs in-process — into a new websocket message
  type and a dashboard panel) before this message arrived with the blueprint. Straightforward,
  bounded, and I can pick it back up and finish it next — say the word.

---

## 6. Corrections made to previous-pass docs as a result of this audit

- `SETUP_GUIDE.md` and `DEEP_SCAN_FINDINGS.md` both referenced `tools/latency.py`, inherited from
  `docs/progress.md` without independently checking the file existed. Confirmed absent (§2); both
  docs corrected to say so plainly rather than repeat a claim I hadn't verified myself.
