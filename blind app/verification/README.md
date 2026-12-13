# `blind app/verification/` — evidence, not tests

One subdirectory: [`kotlin_compile_check/`](kotlin_compile_check/README.md).

This directory exists because of a distinction that cost this project a full silent session:
**a test that passes and a device that works are different claims.**

---

## `kotlin_compile_check/`

A real compile of the guidance-audio and wireless-mode Kotlin files against **the real project code
they depend on**, using a plain (non-Android) Kotlin compiler, with the small set of Android
framework types they touch precisely stubbed in `stubs/`.

**What it proves.** `net/WirelessConfig.kt`, `net/TcpPacketServer.kt`,
`audio/AudioPlaybackServer.kt` and `audio/GuidanceAudioPlayer.kt` — unmodified — compile without
error against the real `io/PacketMuxer.kt`, `io/PacketQueue.kt`, `io/LocalPacketLog.kt` and
`wire/Protocol.kt`. The three lines added to `capture/CaptureController.kt` (reproduced **verbatim**
in `CaptureControllerIntegrationCheck.kt`, not retyped from memory) use the correct argument types
and order. No syntax errors, no type mismatches, no unresolved references.

**What it does not prove.** That the stubs model real Android *behaviour* — they model real
*signatures*, carefully copied, with fake bodies (`MediaPlayer.start()` just flips a boolean). That
a Gradle build succeeds — this bypasses Gradle, the Android Gradle Plugin, manifest merging,
resource processing, build variants and R8 entirely. That audio actually plays through a speaker,
that wireless mode works over real Wi-Fi, or anything else that needs a device to answer.

Its own README states both halves plainly. **Read it before citing it.**

---

## Why this pattern is worth keeping

The rest of `../README.md`'s verification table earns its certainty from hardware: `dropped=0` across
1668 frames, a session that survived `DOZE`/`OFF`/`DOZE_SUSPEND`, a 10-second cable pull that
reconnected with the same session id, and a replay whose SHA-256 over 1702 callbacks matched the
live run byte for byte.

The audio feature had none of that when it was written. Rather than let it sit in the same table as
if it did, the work that *could* be done was done, and the result was labelled with exactly what it
established and nothing more.

That is the same discipline as `_verify_peer_held()`'s banner on the laptop side — *"the phone held
the connection open; audible playback is not proven from this end"* — and as the `derived: true` flag
on intrinsics, and `depth_m: None` instead of a plausible number. **Claim what you established.**

---

## The rule this directory encodes

> **Source present is not code running.**

Verifying a phone feature means grepping the **installed artifact** and reading the phone's own
**logcat** — not trusting a laptop-side probe, and not trusting a green test suite. 598 tests passed
during the session in which the phone was completely mute.

```bash
adb shell pm path com.blindnav.blind_sensor_bridge
adb logcat -s AudioPlaybackServer:V GuidanceAudioPlayer:V CameraCapture:V SensorCapture:V
```

---

## What still needs a device

- Guidance audio, on the current build.
- **Wireless mode.** Implemented, compile-checked, and unverified on hardware — which is the worst
  of the three states, because it looks finished.
