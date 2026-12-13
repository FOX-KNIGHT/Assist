# `mobile_app/` — the prebuilt sensor-bridge APK

The phone-as-camera companion. It streams the camera, IMU, GPS, barometer, audio and device state
to the laptop over USB, so a phone can stand in for the C++ vision rig.

**`blind-sensor-bridge-v1.0.0.apk`** — 46.5 MB, release build, ready to sideload.

> **This directory holds a build artifact, not source.** The source is the sibling checkout
> [`../../blind app/`](../../blind%20app/README.md), which also owns `PROTOCOL.md`, `LATENCY.md` and
> `INTEGRATION.md` — **those files are authoritative**, and where this repo's decoders disagree with
> them, the decoders are what is wrong.
>
> **⚠ Source present is not code running.** The single most expensive failure in this project's
> history was an installed APK that was older than the source and contained **no audio server at
> all**, while every laptop-side check reported the link healthy — `adb forward` accepts a
> connection locally before checking that anything is listening on the phone. Before trusting any
> phone-side claim, **grep the installed artifact and read the phone's own logcat**:
> ```bash
> adb shell pm path com.blindnav.blind_sensor_bridge
> adb logcat -s AudioPlaybackServer:V CameraCapture:V SensorCapture:V
> ```
> The APK in this directory is **v1.0.0 and predates the guidance-audio feature.** Rebuild from the
> source checkout if you need it.
>
> **Whole-system view:** [`../../PROJECT_MASTER_README.md`](../../PROJECT_MASTER_README.md).

---

## Will it run on my phone?

| | |
|---|---|
| **Minimum Android** | 10 (API 29) |
| **Built against** | Android 16 (API 36) |
| **CPU architectures** | `arm64-v8a`, `armeabi-v7a`, `x86_64` — one APK covers all of them |
| **Package** | `com.blindnav.blind_sensor_bridge` |

So yes — **any Android 14+ phone will install and run it**, and so will anything back to Android 10.

**Required hardware:** a rear camera, a gyroscope and an accelerometer. The Play Store would hide
the app from a device lacking these; sideloading onto one would install but not capture.
Barometer, GPS and autofocus are declared optional and their absence is handled — the streams are
simply reported as absent rather than faked.

### It runs everywhere, but the data quality is device-dependent

Two things vary by handset, and the app tells you which you have rather than guessing. Check both
before trusting a recording:

**1. The banner on the main screen.**

- **REAL INTRINSICS** (green) — the camera reports factory calibration
  (`LENS_INTRINSIC_CALIBRATION`). Distances and time-to-collision can be trusted.
- **DERIVED** — no factory calibration, so focal length was computed from the lens focal length and
  physical sensor size. Usable, but it must never be presented as calibrated. The wire format flags
  it `derived: true` and the laptop surfaces that.
- **UNAVAILABLE** — the device exposes neither. The laptop-side bridge **refuses the session
  outright**, because every distance estimate downstream would be running on a guessed number.

**2. `clock.camera_matches_sensors` in the session header.** The camera and the motion sensors only
share a clock when the device reports `SENSOR_INFO_TIMESTAMP_SOURCE == REALTIME`. When it does not,
camera and IMU timestamps live in different domains and any fusion of them is **silently wrong** —
not noisy, wrong. The app checks this at startup, records it in the header, and logs loudly. Do not
collect data on a device where this is false.

Verified working end-to-end on a **Galaxy S23 FE (SM-S711B, Android 16)**: real intrinsics, matching
clocks, 30 fps at 640×480, zero dropped packets over a 30-second session.

---

## Installing

**From the phone:** copy the APK across, open it, and allow installation from unknown sources when
prompted.

**Over USB, with the Android platform-tools:**

```bash
adb install -r mobile_app/blind-sensor-bridge-v1.0.0.apk
```

Grant camera, microphone and location when asked. Location is needed for the GPS stream; denying it
leaves the other streams working.

> **Signing:** this APK is signed with the standard Android debug key, because
> `android/app/build.gradle` maps the release signing config to the debug one. It sideloads fine
> and is what this project uses. It is **not** suitable for the Play Store, and a proper upload
> keystore would be needed first.

---

## Using it

1. Connect the phone by USB with debugging enabled.
2. From the repo root, run the pre-flight — it finds `adb`, installs the APK and sets up the port
   forward:
   ```bash
   py -3 tools/phone_preflight.py --install
   ```
3. Open the app and press **Start**. Confirm the banner reads **REAL INTRINSICS**.
4. On the laptop:
   ```bash
   cd python_engine
   py -3 bridges/phone_bridge_process.py --port 9100 --record walk.bin
   ```
5. Set `VISION_SOURCE=phone_bridge` in the repo-root `.env` and restart the orchestrator.

**Use `adb forward tcp:9100 tcp:9000`, never `9000:9000`** — the Rust governance daemon owns
:9000 on the laptop, and whichever process starts second loses the port.

Recording a `walk.bin` is worth doing on the first run. Afterwards
`bridges/phone_bridge_process.py --replay walk.bin --realtime` reproduces the whole session with no
phone attached, and every downstream change becomes testable without hardware.

---

## Rebuilding it

Source lives in the sibling `blind app/` checkout, not in this repo.

```bash
cd "../blind app"
flutter build apk --release
# output: build/app/outputs/flutter-apk/app-release.apk
```

Copy the result here and bump the filename version. `flutter build apk --split-per-abi` produces
three smaller APKs instead of one universal one, if size matters more than convenience.

Wire format, latency figures and integration rules are documented in that checkout's
`PROTOCOL.md`, `LATENCY.md` and `INTEGRATION.md`. **Those files are authoritative** — where this
repo's decoders disagree with them, they are the ones that are wrong.
