# Latency Budget — and why "under 50 ms end-to-end" is not currently true

Referenced from `python_engine/main.py` (`LAP_BUDGET_MS`). Read this before quoting any latency
figure from this system, in either direction.

## The requirement, and the measurement

The stated system requirement is **total end-to-end processing latency strictly under 50 ms**.

The measured end-to-end latency on the phone-camera topology is **102–109 ms median**, with a
p99 of 130–160 ms. That number is not an estimate. It comes from `tools/latency.py` in the phone
app repo, which flashes the laptop screen at randomised intervals, timestamps each flip after
forcing it to the framebuffer, and watches the incoming camera stream for the brightness edge to
return. It was validated against a simulated stream with a known injected latency of 45 ms and
recovered 46.2 ms after bias correction. `blind app/LATENCY.md` has the full method.

**The 50 ms target is not met, and no change to the laptop-side code can make it met.** That is
worth stating plainly rather than burying, because the failure mode of not stating it is severe:
a system that reports "12 ms" while the user is reacting to a 115 ms old world will be trusted at
walking pace, and at 1.4 m/s, 115 ms is 16 cm of travel that every distance on screen is stale by.

## Where the time actually goes

Measured on a Galaxy S23 FE at 640×480 JPEG, 30 fps over `adb forward`:

| Stage | Cost | Who owns it |
|---|---|---|
| Auto-exposure | ~20 ms (1/50 s against a bright screen) | phone sensor |
| Frame cadence quantisation at 30 fps | 33.3 ms | capture rate |
| ISP + JPEG encode | not yet isolated | phone SoC |
| USB / `adb forward` transport | not yet isolated | link |
| **Laptop pipeline** (`_process_video_frame_inner`) | **the only part this repo controls** | orchestrator |
| Display | ~8–16 ms | laptop panel |

Exposure and cadence alone are ~53 ms, before a single byte reaches this machine. Locking
exposure to 3.03 ms at ISO 1707 was measured to buy about 6 ms of median — real, but an order of
magnitude short of what the target needs.

## What `LAP_BUDGET_MS` is

`LAP_BUDGET_MS` (default 50, `LAP_BUDGET_MS` env var) is the **laptop compute budget**: how long
`_process_video_frame_inner` may take from receiving JPEG bytes to having an action decided. It is
deliberately set to the same number as the system requirement, so that the part of the system that
*can* meet the requirement is held to it.

It is enforced two ways:

1. **Shedding.** The enrichment stages (the four extended Julia calls, face recognition) are
   budget-gated and skipped once a frame is over budget. The critical path — C++ detection,
   tracking, the single top-hazard TTC dispatch — is never shed.
2. **Accounting.** `latency_budget_breaches` counts every frame over budget and is published in
   telemetry. The dashboard shows it beside the latency tile, and the per-stage cumulative
   breakdown appears on screen only while the pipeline is actually over budget.

Measured contributions on this machine, this session:

| Hop | Cold | Warm |
|---|---|---|
| Python → Julia ZMQ round trip (`:5555`) | 13.1 ms | 0.4 ms |
| Python → Rust heartbeat round trip (`:9000`) | — | 0.2–0.7 ms |
| Julia JIT warmup (once, before `:5555` binds) | 284 ms | n/a |

Both IPC hops are comfortably inside a 50 ms compute budget. The Julia warmup happens before the
bridge accepts connections (BUG-59), so it costs startup time, not frame time.

## What this pass changed

- **LATENCY-01.** `CAP_PROP_BUFFERSIZE = 1` on the webcam source. OpenCV returns the *oldest*
  buffered frame; a default depth-4 queue at 30 fps added up to 132 ms of pure age with no way to
  detect it from inside the pipeline.
- **LATENCY-02.** The Rust heartbeat published the literals `"fps": 30, "latency": 33` every two
  seconds, on the same telemetry channel as the frame path's real measurements. A pipeline
  degraded to 4 fps at 240 ms still displayed "30 fps / 33 ms" twice a second. Unmeasured values
  are now omitted entirely, so the dashboard renders `—` rather than a fiction.
- **LATENCY-03.** The budget is now a named constant, enforced, counted, and surfaced.
- **VIDEO-06.** Frames moved from base64-inside-JSON to binary WebSocket messages: measured
  **>32% fewer bytes** on the wire, no `JSON.parse` of a multi-hundred-kilobyte string per frame,
  and no head-of-line blocking of governance alerts behind a large text frame on the shared
  socket.

## What actually reaching 50 ms would require

Not laptop-side optimisation. In rough order of yield:

1. **Raise the capture frame rate.** 33.3 ms of the budget is cadence quantisation at 30 fps.
   60 fps halves it to 16.7 ms; 120 fps to 8.3 ms. This is the single largest available win and
   it is a `CaptureConfig.targetFps` change plus the bandwidth to carry it.
2. **Lock exposure.** Worth ~6 ms measured, at the cost of dynamic range in changing light —
   which for a navigation camera is a real trade, not a free win.
3. **Replace the transport.** `adb forward` over USB is convenient, not fast. A direct Wi-Fi
   link or USB tethering with a tighter stack removes an unquantified but non-trivial hop.
4. **Move detection onto the phone.** The only structural fix. Nothing that requires shipping a
   frame to another machine and back will reach 50 ms glass-to-glass; running the reflex tier on
   the phone's own NPU and reserving the laptop for the slow cognitive tiers is the architecture
   that meets this requirement. That is a significant redesign, not a patch.

Until one of those lands, **budget for ~100 ms of frame age and 130–160 ms at the p99**, which is
exactly what `_process_video_frame_inner` already does: it forward-predicts every `depth_m` by the
measured frame age before the TTC dispatch, because stale depth always reports hazards *further
away than they are* — the one direction a safety system must not be wrong in.
