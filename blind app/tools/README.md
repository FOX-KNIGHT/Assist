# `blind app/tools/` — the latency harness

One file: `latency.py`. It measures **glass-to-glass** latency — the whole loop, from the laptop
screen through the phone's optics, exposure, ISP, JPEG encode, USB transport and receiver decode.

```bash
python tools/latency.py auto --samples 200   # distribution: median, p95, p99
python tools/latency.py compare              # visual ground truth
python tools/latency.py counter              # counter only, for a second display
```

---

## `auto`

Flashes the laptop screen black and white at randomised intervals, watches for each flash to arrive
back through the camera stream, and reports the distribution. It is automatic precisely because a
p99 needs hundreds of samples, which is not something you can gather by photographing a screen.

**It reports a sampling bias of half a frame interval (~16.7 ms at 30 fps) and subtracts it in a
clearly labelled second figure.** A flash can occur anywhere within a frame period, so on average it
waits half a period before any frame captures it. That delay is real for a one-off event but is not
pipeline latency, and quoting it as such would overstate the system by a third.

Validated against a simulated stream with a known injected latency: the bias-corrected median
recovers the injected value to within ~1 ms.

**Percentiles are nearest-rank and deliberately never round down.** Understating the tail is the one
direction a latency figure must not be wrong in. Below 100 samples the report says outright that the
p99 is not yet meaningful.

## `compare`

The ground truth, and it needs no correction: a live millisecond counter beside the most recent
received frame. Photograph the screen — the counter **inside** the frame is what the phone saw, the
counter beside it is now, and the difference is the true glass-to-display latency.

---

## Measured results

200 samples, `auto` mode, 640×480 JPEG at 30 fps, phone pointed at the laptop screen:

| | ms |
|---|---|
| min | 77.1 |
| median | 109.3 |
| p95 | 135.0 |
| p99 | 158.7 |
| max | 228.5 |

Subtracting the half-frame sampling bias gives a median of **92.6 ms** and a p99 of **142.1 ms**.

**The tail is the point.** The median is comfortable, but the distribution reaches 228 ms and
roughly one frame in a hundred lands past 150 ms. For obstacle warning, that is the number to design
against.

Locking exposure to 3.03 ms — 17 ms shorter than the 19.99 ms auto-exposure chooses — moved the
median by only 5.8 ms, so exposure is not the dominant term. It did tighten the tail: p99 improved
10.1 ms, nearly twice the median's gain.

---

## ⚠ Three different latency numbers, and none of them are comparable

| Number | What it measures | Typical |
|---|---|---|
| **This harness** | Glass-to-glass: screen → optics → exposure → ISP → encode → USB → decode | median 109 ms (92.6 bias-corrected) |
| **`receiver.py`'s live print** | Device-timestamp-to-arrival, relative to its own fastest observed packet — excludes everything before the sensor timestamp | ~21 ms in good light |
| **`Brand_New_Day-main/tools/latency_benchmark.py`** | Laptop-side *perception stages only*. Explicitly does **not** measure queueing, contention, IPC or frame age | P50 29 ms |

Quoting one where another is meant is the easiest mistake to make in this project.
[`../LATENCY.md`](../LATENCY.md) has the full treatment.

---

## Verification status

The harness itself is verified **in simulation**. `latency.py auto` has **not been run against the
phone from the engine repo's own loop** — it needs the phone aimed at the laptop screen while the
harness flashes it. Until it is, the figures above are the only glass-to-glass latency numbers this
project has.

## Upgrade notes

- **Run it.** It is the missing measurement, and it is the number that would tell you whether the
  open frame-age problem (master README §4.3) is in the phone, the transport or the clock.
- **Correlate a run with `Brand_New_Day-main/tools/clock_domain_probe.py`.** Between them, a
  timestamped glass-to-glass figure and a timestamped round-trip clock probe separate "the phone is
  buffering" from "the epochs disagree" — which is exactly the question that is still open.
