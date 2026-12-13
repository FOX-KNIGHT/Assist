# `tools/` — diagnostics and probes

Nine standalone scripts. Every one of them exists because something in this system fails
**quietly**, and a laptop-side "looks fine" was not enough.

**Run the first three before trusting a session.**

---

## The pre-flight set

### `phone_preflight.py` (224 lines)

```bash
python tools/phone_preflight.py
python tools/phone_preflight.py --install     # also sideloads the APK
```

Finds `adb` (it ships with the Android SDK platform-tools and is usually *not* on `PATH` — the
script carries its own search list), sets up **both** forwards, and refuses to pretend the link is
up when it is not.

Everything in the phone-bridge path had until then been verified against a synthetic `.bin` written
from `PROTOCOL.md` and decoded by code written from the same `PROTOCOL.md`. That is circular: a
misreading of the spec makes both halves wrong in the same direction and every test passes. This
talks to the real device.

### `audio_loopback_check.py` (283 lines)

```bash
python tools/audio_loopback_check.py              # a real tone through the real wire format — then LISTEN
python tools/audio_loopback_check.py --self-test  # verifies the tool itself, no phone needed
```

**AUDIO-08.** Every component of the guidance-audio path fails quietly *by design*, and correctly
so: `PhoneAudioClient.send_clip` returns `False` rather than raising, because a phone reconnecting
mid-walk is an expected event. The consequence is that a totally dead path and a briefly
disconnected one look identical from the laptop.

For a full session the laptop logged `[TTS] Phone guidance-audio link UP`, counted clips as
delivered, and the user heard nothing — because the installed APK was older than the source and
contained no audio server at all, while `adb forward` accepted the connection locally before
checking that anything was listening on the phone.

**The instruction in the name is not decoration. Listen.** A green result from this tool proves the
bytes reached the phone's socket; only your ears prove playback.

### `clock_domain_probe.py` (171 lines)

```bash
python tools/clock_domain_probe.py
python tools/clock_domain_probe.py --seconds 60
```

**LATENCY-13.** Is the reported frame age real, or a clock artefact? Frame age is
`laptop_now − phone_capture_timestamp` and the two clocks are never synchronised, so a timestamped
round-trip probe is the only way to separate "the phone is buffering" from "the epochs disagree".

**This is the tool for the one open latency issue.** Frame age climbed 246 ms → 2.5 s → 4.2 s →
6.8 s while compute stayed flat. One hypothesis (the publisher's ZMQ `SNDHWM`) was tested, disproven
— sweeping depth 1→1000 gave worst-case lags of 58–112 frames with no trend — and the change built
on it was reverted rather than shipped. Run this before proposing the next hypothesis.

---

## Measurement

### `latency_benchmark.py` (258 lines)

```bash
python tools/latency_benchmark.py                              # run and print
python tools/latency_benchmark.py --save tools/latency_baseline.json
python tools/latency_benchmark.py --compare tools/latency_baseline.json
```

**The regression gate for the safety-critical path**, and the enforcement mechanism behind the
repo's zero-regression latency rule. Reports **P50/P95/P99, never averages** — a mean hides the tail
that actually misses hazards. Flags a regression at >15 % *and* >0.5 ms on P50, and exits non-zero.

Baseline on an RTX 3050 with a real 20 KB phone frame (`latency_baseline.json`,
`latency_baseline_v2.json`):

| stage | P50 | P95 | P99 |
|---|---|---|---|
| jpeg_decode | 1.72 | 2.22 | 3.07 |
| detection_yolo | 13.22 | 19.06 | 21.25 |
| depth | 16.60 | 20.20 | 20.73 |
| **process_frame_total** | **29.08** | **42.30** | **42.75** |
| speech_compose | 0.00 | 0.00 | 0.01 |
| face_payload_b64 | 0.05 | 0.07 | 0.22 |

**What it does NOT measure**, and must never be reported as if it did: queueing, thread-pool
contention, IPC round trips, and frame age. Those need the full system with a phone attached. The
gap is not academic — isolated perception measured 29.5 ms while the same work in-pipeline reported
a median of **248 ms**. Both numbers were true; the difference was contention, and only having both
made it findable. **If something cannot be measured, write `NOT MEASURED` rather than an estimate.**

### `thermal_probe.py` (259 lines)

```bash
python tools/thermal_probe.py --minutes 20
python tools/thermal_probe.py --minutes 5 --label baseline-idle
python tools/thermal_probe.py --minutes 20 --csv runs/after.csv
```

**THERMAL-01.** A repeatable phone thermal/load experiment. Results land in [`../runs/`](../runs/).
Note that `cpu_temp_c` is NaN on the S23 FE — the sysfs thermal zones are not readable by apps —
so the probe works from battery temperature and Android's thermal status.

### `gyro_probe.py` (183 lines)

```bash
python tools/gyro_probe.py --seconds 60
```

**GYRO-01.** Does the gyroscope actually reach the laptop? Requires the phone connected, capture
**started in the app**, and `phone_bridge_process.py` running. Samples the bridge's ZMQ lane
directly.

---

## Viewers

### `detection_viewer.py` (225 lines)

```bash
python tools/detection_viewer.py
```

Live bounding boxes on the laptop screen, from the phone's camera. Until this existed, the only way
to know what the detector was seeing was to read spoken output or scrape logs.

It imports `draw_detections` and `HAZARD_COLOURS` from `gpu_detector`, **the same table the
dashboard overlay uses** — so a box the operator sees here and a `hazard_level` in the log are
always the same claim.

### `phone_viewer.py` (199 lines)

```bash
python tools/phone_viewer.py
```

**Deliberately independent of the orchestrator.** It imports nothing from `python_engine` except
the frame decoder, holds no reference to the FastAPI app, and survives an orchestrator restart.
That independence is the point: this is the tool you reach for when the pipeline is the thing that
is broken. Shows frame age and a horizon derived from the rotation vector.

---

## Simulation

### `fake_gps_publisher.py` (140 lines)

```bash
python tools/fake_gps_publisher.py                # walks a 60 m loop, 1 fix/s
python tools/fake_gps_publisher.py --static       # stationary, to watch fix age go stale
python tools/fake_gps_publisher.py --no-bearing   # omitted fields, to check "n/r" not "0"
```

A synthetic phone, for testing the caregiver map with no handset. It publishes **real `PROTOCOL.md`
type-2 packets onto the bridge's own ZMQ endpoint**, so the whole chain is exercised rather than
just the map widget — which is the reason it is not a hard-coded coordinate in the app.

It is also the only way to see the follow camera and the breadcrumb trail work, because both need a
position that **moves**, and the real `walk.bin` recording carries ~17 fixes across nine minutes
from a stationary desk.

It is not a substitute for the handset: it emits perfect fixes at a perfect cadence, which is the
one thing a real phone GNSS never does.

---

## Files

`latency_baseline.json`, `latency_baseline_v2.json` — the saved baselines `--compare` runs against.

---

## Upgrade notes

- **Promote `clock_domain_probe.py` to a routine check**, not a one-off. Frame age is the open
  safety issue.
- **Add a MOT evaluation tool.** There is currently nothing here that measures tracking quality on
  real data. A script that runs `phone_bridge_process.py --replay` against hand-annotated
  recordings and reports HOTA/MOTA/IDF1 via **TrackEval** would give every tracker change in
  [`../../PROJECT_MASTER_README.md` §5.2](../../PROJECT_MASTER_README.md#52-tracking-the-three-kalman-trackers--what)
  something to be measured against — which is exactly what `VerifyPipeline`'s synthetic-clutter
  test does not provide.
- **Add an annotation tool.** `--record walk.bin` plus byte-exact replay is already a data pipeline;
  it is missing only a labelling step to become a fine-tuning pipeline for the egocentric,
  motion-blurred, frame-clipped frames the current COCO-trained detector handles worst.
- **Wire the benchmark into CI** as a non-blocking report, so a regression is visible on every PR
  rather than only when someone remembers to run it.
