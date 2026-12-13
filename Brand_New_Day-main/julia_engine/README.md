# `julia_engine/` — the physics microservice

A ZMQ REP server on **:5555** that answers 12 request types about kinematics, lethality and crowd
navigation. Started before Python by `Boot-System.bat`.

```bash
julia bridge.jl            # serve
julia test_physics.jl      # 12 tests
julia benchmark_memory.jl  # BenchmarkTools on the two hot functions
```

Requires `ZMQ`, `JSON` and (for the benchmark) `BenchmarkTools`.

---

## Files

| File | Lines | What it is |
|---|---|---|
| **`bridge.jl`** | 382 | The ZMQ REP server. `log_line()`, `warm_jit()`, `start_bridge()`, and the 12-branch dispatch. |
| **`kalman_physics.jl`** | 165 | `module KalmanPhysics` — 15 exported functions across four subsystems. |
| **`social_force.jl`** | 92 | `module SocialForce` — `calculate_repulsive_force`, `calculate_optimal_path`. |
| `test_physics.jl` | 58 | 12 tests over the physics functions. |
| `benchmark_memory.jl` | 26 | `@benchmark` on `calculate_semantic_lethality` and `calculate_ttc`. |

---

## The 12 request types

Every request is `{"type": "<name>", ...}`; every response carries `"status": "success" | "error"`.

| `type` | Blueprint # | Function |
|---|---|---|
| *(anything else)* | 46/48 | **The default lethality path** — `calculate_semantic_lethality`, `calculate_ttc`, `is_critical_threat` |
| `crowd_nav` | 55 | `calculate_optimal_path` — Social Force, returns `force_x`, `force_y` **and `instruction`** |
| `trailer_swing` | 54 | `calculate_trailer_swing` — centrifugal swept path for large vehicles |
| `slipperiness` | 57 | `estimate_slipperiness` from optical reflection |
| `hidden_threats` | 52 | `predict_hidden_threats` — a rolling ball above 1.5 m/s inflates a threat radius behind it |
| `safest_grid` | 49 | `find_safest_grid_center` — lowest-density cell |
| `bounce_trajectory` | 53 | `predict_bounce_trajectory` — elastic collision with restitution |
| `erratism_score` | 51 | `calculate_erratism_score` — stray dog 2.5, autorickshaw 1.8, parked car 1.0, default 1.2 |
| `gap_exploitation` | 50 | `predict_gap_exploitation` — will a two-wheeler take that gap |
| `limb_extension` | 47 | `track_limb_extension` |
| `bbox_flexibility` | 56 | `adjust_bounding_box_flexibility` — non-rigid bodies get a 1.2× box |
| `linear_trajectory` | 44 | `project_linear_trajectory` |

---

## Contracts the Python side depends on

**`mass <= 0.0` is the sentinel, not `== 0.0 || == 1500.0`.** `main.py` deliberately sends
`mass: 0.0` meaning "estimate it from the bbox", and Julia calls
`estimate_dynamic_mass(w, h, d, ρ = 300)`. The old check also treated `1500.0` as a sentinel — but
`KinematicsEngine::EstimateDynamicMass` returns exactly `1500.0f` as a car's *real* mass, the single
most common and most lethal road hazard. Julia therefore threw away the correct value and
re-derived ~3240 kg from a typical 1.8 × 1.5 × 4.0 m box, **more than doubling the lethality index
for exactly the class where accuracy matters most** (BUG-22). Any positive mass is now trusted.

**Velocity sign flips at this boundary.** C++ reports `velocityZ < 0` for closing; Julia needs a
positive closing speed. `main.py` negates. Do not remove that.

**`calculate_optimal_path` returns a 3-tuple**, and the third element matters. It is a
human-readable steering string that already encodes a `steering_mag < 100.0` "is this even worth
mentioning" threshold that Python has no way to reconstruct from the raw force numbers. It used to
be destructured as `fx, fy = calculate_optimal_path(...)` — **Julia's tuple destructuring does not
check arity the way Python's does**, so assigning two names from a three-tuple is not an error; it
silently keeps the first two and drops the third. The instruction was thrown away every time.

---

## Two defects that shaped this file

**`export` is load-bearing.** `kalman_physics.jl` originally exported only four of its fifteen
functions, so the other eleven — all fully implemented — were invisible to
`using .KalmanPhysics` in `bridge.jl`. That, and not a missing dispatch branch, is the root reason
blueprint features 44, 45, 47, 50, 51, 52, 53, 54 and 57 were unreachable: adding an `elseif`
without fixing the export line would have raised `UndefVarError` on the first request.

**Julia block-buffers stdout when it is not a TTY.** This process is a server that never exits, so a
redirected stdout is never flushed and `logs/julia.log` stayed **0 bytes for the entire life of the
run** — on a bridge that was working perfectly. The dashboard's unified log view, whose whole point
is showing real-time logs from every language at once, displayed zero Julia lines, ever. Every
`println` in `bridge.jl` now goes through `log_line()`, which prints *and flushes*. Rust does not
have this problem (its stdout is line-buffered even when redirected), which is exactly what made the
empty `julia.log` look like a Julia fault (LOG-01).

Reproduce it in one line:

```bash
julia -e 'println("one"); sleep(3); println("two")' > f.log   # 0 bytes for 3 s, then 8
```

---

## JIT warmup — do not delete the probe socket

Julia compiles on first call. Measured on a cold bridge, the first `lethality` request took
**224 ms**; every subsequent one was 0–1 ms. Python's dispatch budget at the time was 150 ms, so the
**first high-hazard vehicle of every session received no TTC, no lethality index and no
critical-threat flag** — the one moment the chain exists for — and did so silently, because a
timeout here is a designed graceful degradation and looks identical to Julia being absent.

Each handler compiles separately (`trailer_swing` 182 ms cold, `hidden_threats` 122 ms,
`bbox_flexibility` 98 ms), so warming one is not enough. `warm_jit()` runs **every path once**, plus
the JSON round trip **and a real ZMQ socket round trip**, before binding :5555. Warming only the
physics was measured to be insufficient — 278 ms — because the remaining cost was `ZMQ.recv` /
`ZMQ.send` specialising inside the serving loop. It costs about a second at startup, which is free:
Julia starts before Python and Python's own startup is slower.

---

## Open issue: the budget disagrees with itself (LATENCY-04)

`main.py` defines `CRITICAL_PHYSICS_TIMEOUT_MS = 45` and the top-hazard-vehicle dispatch polls on
that. `bridge.jl` and `test_physics.jl` state the budget as **150 ms in six places**, and
`warm_jit()`'s success criterion — "answers well inside Python's 150 ms budget" — was measured and
tuned against 150, not 45. **Nothing verifies that the warmed first request lands under 45.**

Compounding it: `main.py` creates, connects and closes a **fresh ZMQ REQ socket on every dispatch**,
so each high-hazard frame pays a new TCP connect inside that 45 ms rather than only the first one
paying it.

This is a real safety-budget trade-off — a missed vehicle threat against a blown frame budget — and
it wants a measurement and a decision, not a quiet edit to either number.

---

## Upgrade notes

See [`../../PROJECT_MASTER_README.md` §5.4](../../PROJECT_MASTER_README.md#54-physics-social-force--ttc--what)
for the full argument. In short:

1. **Replace the Social Force Model with ORCA / RVO2.** SFM is a *simulation* model — designed to
   reproduce aggregate crowd statistics, not to plan one agent's next step. Its constants
   (`A = 2000`, `B = 0.08`, goal attraction 1000, thresholds at 100/500/1000) have no natural
   mapping onto "step right". ORCA computes a collision-free *velocity* directly, deterministically,
   in microseconds.
2. **Make TTC two-dimensional.** `distance / closing_speed` ignores lateral velocity entirely, so a
   car crossing your path 2 m ahead at 10 m/s has a TTC of ∞. Compute TCPA/DCPA from the full
   relative velocity vector.
3. **Delete or rename `SimpleStateSmoother`.** It is an exponential moving average with
   `alpha = 0.3`, in a file called `kalman_physics.jl`. That is a trap for the next reader.
4. **Fix the budget contradiction** with a measurement, and hold **one persistent REQ socket** on
   the Python side.
5. **Compile a sysimage with `PackageCompiler.jl`** if this tier stays — it removes the JIT warmup
   problem at the root rather than working around it.
6. **Or delete this tier.** Count its real cost: an extra language runtime, a JIT warmup that had to
   be extended to include a ZMQ round trip, a 45-vs-150 ms budget contradiction, a fresh TCP connect
   per dispatch, `[Julia: timeout]` being indistinguishable from "Julia is not running", and a
   boot-order dependency that silently disabled the whole tier on every boot until BOOT-02 was
   found (`Boot-System.bat` hardcoded a juliaup path pinned to one patch release; `logs/julia.log`
   was 44 bytes reading *"The system cannot find the path specified."*). The workload is ~200 lines
   of arithmetic that NumPy does in microseconds, in-process, with no IPC at all.
