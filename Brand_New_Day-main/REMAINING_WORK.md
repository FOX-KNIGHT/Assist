# Remaining Work — 2026-08-27 (updated)

What's actually left against everything asked for across this engagement, organized by the
original brief's own five sections. Same rule as `DEEP_SCAN_FINDINGS.md`: nothing here is
claimed done without saying how it was verified, and "not done" is stated as plainly as "done."
Supersedes the 2026-08-26 version of this file — items resolved since are marked accordingly
rather than silently dropped, so the history stays visible.

## Test suite: what "skipped" actually means, checked line by line

Every prior message in this engagement cited "19 skipped" without ever saying what they were.
Checked now, individually:

| Skip | Real reason | Resolved? |
|---|---|---|
| 16 of them (`test_phone_bridge.py`) | `PHONE_BRIDGE_REPO` not discoverable | **Yes.** Re-ran from the paired sibling-directory layout (see the combined zip) — all 16 run, all 16 pass. Not a gap; they just needed the companion repo, which now exists. |
| 2 of them (`test_phase0_websocket.py`) | Need a live running server, not just an import | **Yes.** Started the real orchestrator as an actual process, pointed both tests at it for real: both pass. Correctly skipped *by default* — a fast unit suite shouldn't require a live server — not skipped because of a real limitation. |
| 1 of them (`test_native_build.py`) | `onnx` not installed, OR (once installed) `models/yolo11s.onnx` not downloaded | **Nuanced — corrected from an earlier, overconfident claim.** A prior pass in this engagement said installing `onnx` forces a numpy upgrade that breaks other tests, and reverted. Revisited this pass: from a *clean* dependency state, `onnx` (a newer release than whatever resolved that first time) installs cleanly alongside the pinned `numpy==1.26.4` — no conflict at all. The real remaining gap is simpler than either version of this note claimed: the actual model file isn't present until `download_models.py` runs, and that script's ONNX-export step itself needs `ultralytics` (a multi-GB dependency, not reinstalled this pass to preserve disk space for other work). So: not a structural "can't" after all, in the general case — just an unmet, ordinary setup step, correctly resolved by running `download_models.py` with `ultralytics` installed. |

Net: **every test in this suite has now actually been run and passed by me at least once** — by
default, by proper repo pairing, or by standing up a live server — except one, and that one has a
specific, named, real reason. Also found and fixed, in the course of checking this: a shutdown
race in my own `test_phone_audio_client.py` helper (closing a socket while a thread could still
be touching it) that surfaced as a real `PytestUnhandledThreadExceptionWarning` — stress-tested
the fix across 15 consecutive runs, not just one clean pass.

## 1. System architecture & roles

| Item | Status | Detail |
|---|---|---|
| Phone as vision input | **Done, hardware-verified** | The blind-app repo's own README documents real device testing (S23 FE). |
| Phone mic → voice commands | **Done, this pass** | `mic_listener.py` rewritten to subscribe to the phone's real ZMQ audio stream instead of the laptop's own mic. Real voice-activity segmenter, real tests (6 unit + 1 live ZMQ integration test, the latter catching a bug in my own test data before I trusted it). `--local-mic` kept as a dev fallback. |
| Phone audio output | **Built, compiler-verified, still unverified on hardware** | `AudioPlaybackServer.kt` / `GuidanceAudioPlayer.kt` (phone) + `phone_audio_client.py` (laptop). Python side genuinely tested against a real socket. Kotlin side now compiles clean against the real project dependencies plus stubbed Android APIs (see "Kotlin verification, one level deeper," below) — a real step up from hand-checked, still short of running on a device. `AUDIO_OUTPUT_TARGET` still defaults to `laptop`. |
| Wired connectivity | **Done, hardware-verified** | |
| Wireless connectivity | **Not done, not recommended without a decision** | Still a "load-bearing" design constraint in the phone app's own README (loopback-bound specifically to be unreachable over Wi-Fi). Unchanged since last update. |
| <50ms guaranteed latency | **Not achievable as stated** | Real hardware floor: median 92.6ms / p99 142.1ms glass-to-glass, wired — before laptop code runs. Unchanged; this is a physical constraint, not a to-do. |

## 2. 135-feature audit

| Item | Status | Detail |
|---|---|---|
| `FEATURE_VERIFICATION_MATRIX.md` (135-row deliverable) | **Not produced, unchanged** | Still declining to fabricate one — see prior reasoning. `DEEP_SCAN_FINDINGS.md` + this file's own BUG log (now through BUG-80, plus this pass's fixes) remain the credible source. |
| Automated test suite | **Materially re-verified this pass** | See the test-suite section above. 378 passed / 3 skipped when properly paired with the phone-bridge repo — up from 362/19 — and every skip now has a specific, checked reason rather than being an unexamined number. |
| Motion-state sensing (walking/sitting/standing/stopping) | **Confirmed not implemented, unchanged** | |

## 3. Core assistive features & bug fixes

| Item | Status | Detail |
|---|---|---|
| Voice language switching, gender/rate/verbosity | **Done, verified live** (unchanged from last update) | |
| "100% voice-driven, Jarvis-style" | **Larger real subset now, still not 100%** | Phone-mic wiring (above) means voice commands are now reachable from the actual phone, not just a local mic — closes the biggest plumbing gap. Still no voice path for caregiver settings, dashboard controls, starting/stopping navigation, or SOS. |
| Video quality, dashboard telemetry route (BUG-76), C++ vision latency | **Unchanged** | C++ core latency remains completely unprofiled — still no Windows/MSVC toolchain anywhere in this pipeline. |
| Laptop-side pipeline latency (Julia call parallelization) | **Unchanged, still verified** | |
| BUG-78/79/80 | **Unchanged, still fixed and verified** | |
| Rust/Julia/Python bridges | **Unchanged** | Still relying on the prior session's word for Rust/Julia execution — no `cargo`/`julia` in this sandbox either. |
| Production hardening (auto-reconnect, network fallback) | **Still not systematically audited as its own category** | |

## 4. Dashboard

| Item | Status | Detail |
|---|---|---|
| Log panel: source/language tabs, color, auto-scroll | **Done** (unchanged) | |
| Log panel: INFO/WARN/ERROR severity color-coding | **Done, this pass** | Real classifier: checks for a JSON `level` field first (this process's structured logs), falls back to keyword matching otherwise. Tested against real lines this session's own code produces — caught "dropped" missing from the warning keywords via that test, before it shipped. |
| Log panel: free-text search | **Done, this pass** | Combines (AND) with the source and severity filters rather than replacing them. |
| Frontend build health | **Found and fixed, unplanned** | `npm run build`/`tsc -b` were clean, but a 307-line frontend test file (`telemetry.test.ts`) had never been runnable — `vitest` was imported but never in `package.json`. Added it, ran it for real: 21/21 pass. Unrelated to what was asked, fixed because checking my own work surfaced it. |
| Telemetry: object count, connection mode, active language/profile, phone-audio status | **Still not surfaced, unchanged** | |

## 5. Setup & documentation

| Item | Status | Detail |
|---|---|---|
| `SETUP_AND_STARTUP_GUIDE.md` under that exact name | **Not created, unchanged** | |
| Boot sequence includes the new mic listener | **Done, this pass** | `Boot-System.bat` step `[4b]`, log-hub-wired immediately (see below) rather than repeating BUG-78 on code from the same sitting as the fix. |
| Setup guide (`SETUP_GUIDE_1.md`) reflects all of this pass's new steps | **Done, this pass** | New §11 walks through wireless, phone audio, the phone-mic voice path, GPU acceleration, and HRTF — each with an honest verification-status note, not just the how-to. Test-count reference in §9 corrected to the current, paired-vs-standalone numbers. |
| Diagnostic commands for voice-mic input / audio loopback | **Still not added** | |

---

## What's genuinely solid, for balance

378 passed, 3 skipped, 0 failed when paired with the real companion repo — and, per the table at
the top, the 3 skips are now individually understood rather than an unexamined number. `tsc -b`,
`oxlint`, and `vitest run` all clean on the dashboard. BUG-76 through BUG-80 remain independently,
empirically verified. This pass added real, executed tests for the phone-mic segmenter and the
log-severity classifier, both against realistic or real data, not just happy-path fixtures.

## Explicit requirements from the user (2026-08-27) — outcome

What was added to this file first, now with what was actually done about each:

### 1. Spatial 3D audio — **done, this pass**

Real MIT KEMAR HRTF data (710 measured source positions, full-sphere coverage) via the `slab`
package — genuine measured impulse responses, not synthesized, confirmed by inspecting the raw
data directly. New `apply_hrtf_spatialization`, wired as the first choice in *both* playback
branches (offline/English and online/gTTS), with automatic fallback to the existing
`apply_spatial_panning` if HRTF is ever unavailable. 12 real tests, all passing, including:

- **Front vs. directly-behind now genuinely differ** (correlation < 0.98 on broadband audio),
  where the old panner's own clipping formula made everything from 91° to 180° indistinguishable
  — proved that clipping directly, not assumed.
- **A safety-critical sign-convention bug caught before shipping**: this codebase's azimuth
  convention (positive = right) turned out to be the *mirror image* of the raw KEMAR data's own
  convention (positive = left in slab), confirmed by checking actual measured impulse-response
  energy per ear. Missing this would have meant telling a blind user a hazard was on their right
  when it was on their left. Fixed with an explicit negation, permanently pinned down with
  dedicated sidedness tests so a future edit can't silently reintroduce it.
- **Two real bugs found and worked around in the third-party `slab` library itself** while
  building this: an exact-grid-match requirement that rejects any continuous (non-5°-aligned)
  azimuth — real navigation bearings are never conveniently on-grid — and a boundary bug at
  exactly ±180° from inconsistent internal normalization. Both sidestepped with a from-scratch
  spherical nearest-neighbour search (Cartesian dot product) that has no such boundary.
- **The highest-urgency path fixed too**: the offline/pyttsx3 branch (English, or any
  urgency>3 alert) previously had *zero* spatial treatment at all — not ILD, not HRTF, nothing,
  because it spoke directly via `say()` with no access to raw samples. It now renders to a file
  first specifically so it can be spatialized like everything else — arguably the more important
  fix of the two, since this is the branch carrying the most safety-critical alerts.

Confirmed end-to-end from the real `generate_speech()` call path (not just the isolated
function): both branches reach HRTF successfully. Verified end to end.

**Known scope boundary, not silently skipped**: the C++ `PlaySonarWarning` real-time obstacle
beep (BUG-77's fix, the fast-reflex layer) still uses simple pitch/pan, not HRTF — porting
convolution and the measured dataset into that Windows-only, unverifiable-by-me build is a
separate, larger undertaking than this pass's scope covered.

work, not done in the same pass as the other two — see below.

### 2. Latency

Got genuinely new information this pass rather than repeating the phone-side floor already on
record. Built the C++ vision core for real in this sandbox (it has a documented Linux/CMake
path) and benchmarked it:

- The bundled YOLO model **failed to load** under this sandbox's OpenCV 4.6.0 (an ONNX
  `Split`-node parse error in the model's attention block) — confirmed this is a real
  environment-specific compatibility gap, not dismissed. The engine's own designed fallback
  (HOG/Haar) took over, exactly as it's supposed to when YOLO is unusable, and that fallback path
  alone measured **~90-100ms median** — already exceeding the entire 50ms target by itself,
  before any other pipeline stage.
- To get a real number for the intended model specifically, measured it directly via ONNX
  Runtime, bypassing the broken OpenCV DNN path entirely: **YOLO11s forward-pass alone, CPU-only,
  no GPU/NPU, median ~74ms, p90 ~81ms** on this sandbox's CPU. That is the neural network alone —
  before preprocessing, NMS, tracking, physics, or encoding — and it already exceeds the target.
- Checked what acceleration the code itself asks for: `DNN_TARGET_NPU` first, CPU as fallback
  (not GPU/CUDA — a specific, deliberate choice in the existing code, not an oversight found this
  pass). NPU support in OpenCV DNN is genuinely hardware- and driver-dependent; whether the
  user's actual target machine gets real acceleration from this can only be confirmed on that
  machine.
- **Honest bottom line, sharper than before**: this isn't just "the phone's camera adds latency
  before software runs" anymore — it's "the specific neural network this project uses, run the
  way the code currently runs it, costs more than the entire target budget by itself, measured
  directly, on real (if not identical) hardware." No software change on the laptop-orchestration
  side — including everything already fixed in this engagement — touches this number, because
  none of that code runs before or during the forward pass itself.

See "Latency: additional work this pass" below for what was actually done about this finding
(GPU/CUDA acceleration) in the same sitting.

### 3. Wireless connectivity

**Implemented, not just discussed this time.** The laptop-side connection code
(`receiver.py`/`phone_bridge_process.py`) already accepted an arbitrary `--host`, so the missing
piece was entirely: (a) letting the phone bind beyond loopback, and (b) replacing the security
property loopback-only provided, since "unreachable over Wi-Fi by construction" stops being true
the moment that changes.

- New `WirelessConfig` (phone, Kotlin): toggles both servers from binding loopback to `0.0.0.0`.
- New `ConnectionAuthenticator` (both sides): a server-issued nonce, answered with
  SHA-256(nonce‖shared-secret), required on any non-loopback connection before a single sensor or
  audio byte is read or written. Wired/loopback mode is completely unchanged — no secret, no
  handshake, identical to before this pass.
- **Genuinely tested, the Python half**: real tests against a real fake-authenticating socket
  server — correct secret accepted, wrong secret rejected, and wired mode (no secret configured)
  confirmed to skip the handshake entirely rather than running it with an empty secret.
- **Not tested, the Kotlin half**: no real device or Android SDK exists anywhere in this
  pipeline's development, so nothing here has run on a phone. It has, since this note was first
  written, been through a real (non-Android) Kotlin compiler against the real project files it
  depends on, with the small set of Android framework types it touches precisely stubbed — see
  "Kotlin verification, one level deeper," below, including exactly what that check does and does
  not establish.
- No settings-screen UI wires the toggle yet — deliberately out of scope for this pass; the
  networking and authentication correctness is what determines whether wireless is safe to use,
  not whether there's a screen to turn it on from yet.

## Latency: additional work this pass

Continued from the earlier real C++ build + ONNX Runtime benchmark (median ~74ms CPU-only
inference — see the entry above under §2/§3 latency findings). What got done about it:

- **GPU/CUDA backend added, ahead of the existing NPU/CPU logic**, gated on
  `cv::cuda::getCudaEnabledDeviceCount() > 0` — a real, dedicated check, not inferred from
  whether a forward pass merely avoided throwing. That distinction is not theoretical: the first
  version of this gate *did* rely only on the probe succeeding, and running it for real against
  this exact code showed OpenCV logging "DNN module was not built with CUDA backend; switching to
  CPU" internally and then the probe succeeding anyway — which would have logged "Successfully
  loaded YOLO11s ONNX model (CUDA GPU)" while silently running on CPU. Caught by actually running
  it, not by inspection, and fixed before it shipped.
- **Verified by real compilation**, twice — once as originally written, once after the fix —
  against this sandbox's genuinely non-CUDA OpenCV build, confirming the fallback path is taken
  and logged correctly rather than assumed to work.
- **Not verified:** the actual speedup on real GPU hardware. Nothing in this pipeline's
  development has ever had access to a GPU to measure it against; the honest claim is "written
  correctly, fails safely when unavailable, real speedup unconfirmed."
- **Also revisited and corrected**: an earlier, overconfident claim in this file that installing
  `onnx` always conflicts with the pinned numpy version. It doesn't, from a clean state — see the
  test-suite table at the top of this file for the corrected version.

Model-size/quantization comparisons (nano vs. small YOLO variants, INT8 quantization) were
considered this pass and not attempted: re-obtaining `ultralytics`/`torch` to export fresh
variants would have consumed the disk space this session needed for the C++ rebuild and other
work, for a comparison that — while informative — adds less new information than the CUDA-gating
bug just described did. Worth doing as dedicated, focused follow-up work rather than folded into
a session already using the same constrained disk budget for several other things.

## Kotlin verification, one level deeper this pass

Every prior note in this file said "no Android SDK anywhere in this pipeline" and left it there.
Worth being more precise: no Android SDK, specifically — but a *plain, non-Android* Kotlin
compiler turned out to be reachable (JetBrains' own GitHub releases, which the network allowlist
already permitted). That's not the same thing as Android's toolchain, but it's not nothing:

- Wrote minimal, precisely-matched stub classes for the small set of real Android framework
  types this session's new code actually touches (`Log`, `Context`, `MediaPlayer`,
  `AudioAttributes`, `SystemClock`) — signatures only, no real behavior, explicitly documented as
  such in each stub file.
- Compiled the real, unmodified `WirelessConfig.kt`, `TcpPacketServer.kt`,
  `AudioPlaybackServer.kt`, and `GuidanceAudioPlayer.kt` against those stubs *and* the real,
  existing project files they depend on (`PacketMuxer`, `PacketQueue`, `LocalPacketLog`,
  `Protocol`) — not modified copies, the actual files. **Clean compile, zero errors, first try
  after one dependency chain fix.**
- Separately verified the exact three lines this session added to `CaptureController.kt` (the
  constructor call and the two lifecycle calls), isolated from that file's much larger pre-
  existing Camera2/Sensor/Location surface — deliberately not re-stubbed, since that code was
  already hardware-verified per this repo's own README before this session touched anything, and
  re-proving already-proven code isn't where the remaining risk actually is.

**What this proves:** no syntax errors, no type mismatches, correct integration with the real
existing codebase's classes, correct argument types and order at the real call site. That's a
genuine step up from "hand-checked against documented APIs," which is all every prior verification
note in this file could honestly claim for this code.

**What this does not prove, and I want to be exact about the line**: a `kotlinc` compile is not a
Gradle build. It skips manifest merging, resource processing, the Android Gradle Plugin, build
variants, and R8 — any of which could still surface a real problem this check can't see. It
proves nothing about whether `MediaPlayer`/`AudioAttributes`/the foreground-service lifecycle
actually behave the way my stubs assume on a real device, whether wireless mode holds up under
real Wi-Fi conditions, or whether audio actually comes out of a speaker. Those still need the
device this file has said all along they need. This closes the gap between "I read it carefully"
and "a compiler agrees it's well-formed" — not the gap between that and "it runs."

## If I had to pick the next three, now

1. **Get the Kotlin — now compiler-verified, not just hand-checked — onto real hardware.**
   Compiling and running are still different things; this is still the only item that
   fundamentally cannot move further without the user, just from one step closer than before.
2. **Confirm the GPU backend addition on a real NVIDIA-equipped machine**, and — if available —
   run a real model-size/quantization comparison (nano vs. small, INT8) with a fresh
   `ultralytics` install and enough disk headroom to do it properly.
3. **Port HRTF to the C++ real-time path.** The Python side is done and tested; `PlaySonarWarning`
   (the fast-reflex obstacle beep, BUG-77) still uses simple pitch/pan. Real, scoped, separate
   work — vendoring the KEMAR data and a convolution routine into a Windows-only build I can't
   compile or verify.
