# `admin_app/android/` — the Android target

Standard Flutter Android scaffolding, plus two build workarounds that are load-bearing. Both are
recorded in the Gradle files themselves; this file explains why.

`app/src/main/kotlin/com/blindnav/guardian_admin/MainActivity.kt` is the only Kotlin here — a bare
`FlutterActivity`. All logic is Dart.

```bash
flutter build apk --release     # -> build/app/outputs/flutter-apk/app-release.apk
flutter build appbundle
```

---

## 1. R8 is off, deliberately, and turning it back on breaks the map

`app/build.gradle.kts` sets `isMinifyEnabled = false` for the release build.

MapLibre renders through an **Android platform view**, and R8 rewrites enough of that path to make
it NPE at runtime. The symptom is not a crash and not a stack trace the user sees: the map renders
**black**, with the rest of the app working perfectly.

Diagnosed by bisecting on build type — `--debug` and `--profile` render buildings, marker and trail
with zero exceptions; `--release` with R8 renders black.

The consequence of "fixing" this without reading the comment is an APK that ships, installs, runs,
and shows a caregiver a black rectangle where the location is meant to be. If you want R8 back, you
need the ProGuard keep rules for MapLibre's platform-view classes first, and you need to verify a
release build **on a device**, because no test in this repo can see it.

## 2. The ktlint version has to be supplied from our side

`settings.gradle.kts` injects a version for `org.jlleitschuh.gradle.ktlint`.

`maplibre_android` 0.3.6 applies that plugin in its own `build.gradle.kts` **with no version**,
which Gradle cannot resolve:

```
Plugin [id: 'org.jlleitschuh.gradle.ktlint'] was not found in any of the following sources
```

The build then fails before compiling a single line of our own code. This is a packaging defect in
that published package.

The fix supplies the version through a `pluginManagement` resolution strategy from our side, rather
than patching the pub cache — a pub-cache edit is machine-local and lost on the next cache clean, so
it would work for exactly one developer on exactly one machine.

---

## Signing

Release signing is mapped to the debug config, as it is in the sensor-bridge app. The APK sideloads
fine and is what this project uses. **It is not suitable for the Play Store** — a proper upload
keystore would be needed first.

## Emulator

Enter `10.0.2.2:8000` as the engine address. Inside an Android emulator `127.0.0.1` is the emulator
itself; `10.0.2.2` is the host laptop. The app says so in its own hint text.

Verified on `emulator-5554` (Android 17, API 37) against the live engine: connected, map centred on
the recorded fix, 100 m accuracy circle at true scale, fix age ageing amber past 10 s, and
`speed` / `heading` showing `n/r` because the phone did not report them.

## Permissions

Only `INTERNET`. This app has no sensors of its own — it fetches a position the assisted person's
phone produced and the laptop relayed. It never asks for location, camera or microphone, which is
the correct posture for a monitoring app and worth keeping that way.
