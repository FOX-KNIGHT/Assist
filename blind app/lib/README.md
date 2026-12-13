# `blind app/lib/` — the Flutter control shell

Four files, 1146 lines. **This is a control surface, nothing more.**

| File | Lines | What it owns |
|---|---|---|
| `main.dart` | 554 | The app, the MethodChannel/EventChannel wiring, start/stop, the status map |
| `ui.dart` | 196 | The design system and the readiness derivation |
| `config.dart` | 118 | `CaptureSettings` and the device-reported exposure limits |
| `config_panel.dart` | 278 | The configuration controls |

---

## The boundary that is load-bearing

**No sensor or frame data crosses the Flutter platform channel.** Flutter sends configuration down
and reads a status map back up. Capture, framing, networking and audio playback are entirely Kotlin
(see [`../android/README.md`](../android/README.md)).

This is not a style preference. Camera frames at 30 fps and IMU at 200 Hz would have to be
serialised across the platform channel to reach Dart, which would spend CPU and add latency on the
one path that must have neither. Flutter here is a control shell over a native capture stack.

---

## `ui.dart` — a worn app, not a watched one

This app is opened to answer **one question — *is my system ready?*** — and then put in a pocket.
So the primary screen is a single verdict in large type with a short readiness list under it, and
every number an engineer might want is one tap away in Diagnostics rather than competing with that
verdict.

The readiness derivation is split out of `main.dart` so it can be unit-tested without pumping a
widget tree.

**The "premium" here is deliberately not effects.** No blur, no gradient mesh, no glow, no particle
field, and nothing animates while the screen is idle. It comes from a restrained near-black ground,
one accent, semantic colour used **only** for state, generous spacing, tight typographic tracking,
and short state-change transitions.

That is also the cheap option, which matters on a device whose CPU and GPU are simultaneously
encoding JPEG, batching IMU at 200 Hz and running two TCP servers. UI effects here would be taken
directly out of the capture budget.

### The intrinsics banner

The one thing to check before walking anywhere.

| Banner | Meaning |
|---|---|
| **REAL INTRINSICS** (green) | `LENS_INTRINSIC_CALIBRATION` returned factory calibration |
| **DERIVED INTRINSICS** (amber) | `fx`/`fy` computed from focal length and physical sensor size, flagged `derived: true` on the wire. Usable, but the principal point is assumed to be the array centre |
| **NO INTRINSICS** (red) | Neither path worked. Distance and time-to-collision downstream are ungrounded. **Do not collect data on this session** |

On the S23 FE this is **green** — factory calibration is present (fx 2873.58, fy 2870.87,
cx 2034.86, cy 1534.55, skew 0, on the 4080×3060 pre-correction active array). Most Samsung devices
return null and show amber; that is the expected result, not a fault.

---

## `config.dart` / `config_panel.dart` — the settings split

Two classes of setting, and the difference is enforced in the UI:

**Session-shape settings** — resolution, frame rate, pixel format — need a **new Camera2 capture
session**, so they are editable only while idle and the controls grey out during capture. Accepting
a change and silently ignoring it would be worse than refusing it.

**Exposure** is different. AE lock, exposure time and ISO apply to the **running** session, because
tuning an exposure blind and restarting to see the result is not a workable way to set one.

The sliders bound themselves to the ranges **the device reports** rather than to invented limits,
and exposure uses a logarithmic scale since it spans several orders of magnitude.

Defaults in `CaptureSettings`: 640×480, 30 fps, JPEG at quality 85, AE unlocked, exposure 5 ms.

The local `.bin` log can be exported through a share sheet **including while a session is running** —
the log is flushed per batch, so what is handed over is complete up to that moment.

---

## Tests

`../test/` — `widget_test.dart`, `ui_test.dart`, `config_panel_test.dart`.

```bash
flutter test
```

---

## Non-goals for this directory

No object detection, no spatial audio synthesis, no TTS generation, no navigation logic. The phone
does not decide what to say and computes nothing about the scene; all intelligence stays on the
laptop.

**Amended:** the app now *plays* pre-rendered audio clips the laptop sends it. Audio **output** is
no longer a non-goal; audio **generation** still is.

---

## Upgrade notes

If detection ever moves onto the phone (master README §5.10.1 — the single largest architectural
upgrade available, and the one that dissolves the open frame-age problem), that work belongs in
**Kotlin**, alongside capture, not here. This boundary should survive it: Flutter sends config down
and reads status up, and nothing high-rate crosses the channel.
