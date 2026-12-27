# Latency

Everything measured on a Galaxy S23 FE (SM-S711B, Android 16) at 640x480 JPEG,
30 fps, over `adb forward`.

## Two different numbers, often confused

The project produces two latency figures that are **not comparable**. Quoting one
where the other is meant is the easiest mistake to make here.

| | what it measures | typical value |
|---|---|---|
| **Receiver relative latency** — the `lat` column in `receiver.py` | host arrival time minus device timestamp, offset so the fastest observed packet reads zero | 0.5-2.4 ms for IMU, ~21 ms for frames in good light |
| **Glass-to-display latency** — `tools/latency.py` | the entire loop: laptop display, phone optics, exposure, ISP, encode, USB, receiver | median ~102-109 ms |

The receiver's number is a **relative** diagnostic. It is measured against its own
fastest packet, so it cannot see any constant delay common to every packet, and it
starts counting at the sensor timestamp — excluding exposure, ISP and encode
entirely. It is useful for spotting queue build-up and stalls, not for answering
"how old is this picture".

Only the harness number is a real end-to-end latency. Use it for anything
safety-related.

## How the harness measures it

`tools/latency.py auto` flashes the laptop screen between black and white at
randomised intervals, timestamps each flip after forcing it to the framebuffer,
and watches the incoming camera stream for the brightness edge to come back. The
gap is one sample. Randomised intervals matter: a fixed period beats against the
30 fps frame cadence and biases every sample identically.

`tools/latency.py compare` is the ground truth the original spec describes — a
live millisecond counter beside the most recent received frame. Photograph the
screen; the counter *inside* the frame is what the phone saw, the counter beside
it is now. It needs no correction of any kind, but yields one sample per
photograph, which is why it cannot produce a p99.

### The half-frame sampling bias

A flash can occur anywhere within a frame period, so on average it waits half a
period before any frame captures it. At 30 fps that is **16.7 ms** of pure
sampling artefact included in every automatic sample.

The harness measures the actual frame interval, reports the bias explicitly, and
prints a bias-corrected median and p99 alongside the raw figures. It does not
silently subtract it: for a one-off event the delay is real, it just is not
pipeline latency.

This was validated against a simulated 30 fps stream with a known injected
latency of 45 ms. The harness recovered a median of 62.3 ms — the injected value
plus almost exactly half a frame — and the bias-corrected figure came back at
46.2 ms.

### Why percentiles are nearest-rank

`percentile()` rounds **up**, never down. Rounding to the nearest index can
understate the tail, which is the one direction a latency figure must not be
wrong in. Below 100 samples the report states outright that the p99 is not yet
meaningful — with 100 samples a p99 is barely distinguishable from the maximum.

## Results

640x480 JPEG at 30 fps, phone aimed at the laptop screen.

### Baseline, auto exposure

200 samples:

| | ms |
|---|---|
| min | 77.1 |
| median | 109.3 |
| p95 | 135.0 |
| p99 | 158.7 |
| max | 228.5 |
| stdev | 18.4 |

A 150-sample repeat later in the session gave median 107.7, p99 140.2, max 142.0,
so the median is stable to about 2 ms between runs. The 228 ms maximum in the
first run did not reproduce and should be treated as a single excursion rather
than a characteristic of the system.

### Controlled comparison: does exposure dominate?

Auto-exposure settles at **19.99 ms** against a bright screen. That is 1/50 s —
the anti-banding exposure for 50 Hz mains — and the camera varies *ISO*
(568-1262) rather than exposure to track brightness. So the common assumption
that a bright scene means a short exposure is false on this device.

Locking exposure to 3.03 ms at ISO 1707, same phone position, 150 samples each:

| | auto, 19.99 ms | locked, 3.03 ms | delta |
|---|---|---|---|
| min | 67.8 | 63.7 | -4.1 |
| median | 107.7 | 101.9 | **-5.8** |
| p95 | 131.6 | 122.2 | -9.4 |
| p99 | 140.2 | 130.1 | **-10.1** |
| max | 142.0 | 133.6 | -8.4 |
| stdev | 15.7 | 13.2 | -2.5 |

**Removing 17 ms of exposure bought about 6 ms of median.** Exposure is not the
dominant term.

What locking does buy is a tighter distribution: the p99 improved almost twice as
much as the median, and the spread narrowed. The value of AE lock here is
predictability rather than speed — which is the same reason the original spec
asked for it.

## Where the time actually goes

Measured, not guessed:

- **Exposure: about a third of its own duration.** 17 ms less exposure gave 6 ms
  less latency.
- **Transport and payload size: negligible.** Stripping the JPEG padding cut
  frames 20x, from 108 KB to 5.4 KB, and moved the receiver's relative latency
  not at all. Raw 450 KB I420 frames at 13.5 MB/s show the same figure. USB is
  not the bottleneck at these rates.
- **Frame cadence: 33.3 ms of quantisation**, inherent at 30 fps.

Not yet isolated, and together accounting for most of the remaining ~85 ms
bias-corrected median:

- ISP processing on the phone
- JPEG encode
- The laptop's own display latency, which the flash method necessarily includes
  on the emit side
- Receiver decode and dispatch

**The obvious next experiment** is a `latency auto` run in raw YUV mode. That
removes JPEG encode from the path entirely at the cost of 13.5 MB/s, and the
difference is the encoder's contribution. It has not been run.

## What this means for the main project

- **Budget roughly 100 ms of age on every frame**, and 130-160 ms at the p99.
  A frame handed to the vision engine describes where the world was a tenth of a
  second ago. At walking pace, ~1.4 m/s, that is around 14 cm of travel per
  frame, and over 20 cm in the tail.
- **The tail is the design target, not the median.** One frame in a hundred
  arriving 150 ms late is what determines whether a warning lands in time.
- **IMU is two orders of magnitude fresher than video.** IMU packets arrive
  within a few milliseconds of the sample; frames within ~100 ms. Anything fusing
  them must align on device timestamps rather than assuming they arrive together.
  This is precisely why every packet carries a device timestamp and nothing is
  ever stamped at receipt.
- **Lock exposure for predictability** on any run where timing consistency
  matters more than image brightness.

## Re-measuring

```bash
adb forward tcp:9100 tcp:9000
# start capture in the app, aim the phone at the laptop screen, hold it still
python apps/sensor_bridge/tools/latency.py auto --port 9100 --samples 200
```

Use 200 or more samples before quoting a p99. For a reading that needs no bias
correction, use `compare` and photograph the screen.
