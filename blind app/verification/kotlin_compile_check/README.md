# Kotlin compile check — what this is, and isn't

No Android SDK, emulator, or device existed anywhere in this repo's AI-assisted development.
`dl.google.com` and the Android Gradle Plugin's dependency sources were never reachable from that
environment. What *was* reachable: a plain, non-Android Kotlin compiler, from JetBrains' own
GitHub releases. This directory is what came of that — a real compile of this session's new
Kotlin files against the real project code they depend on, with the small set of Android
framework types they touch stubbed out.

## What this proves

- `net/WirelessConfig.kt`, `net/TcpPacketServer.kt`, `audio/AudioPlaybackServer.kt`, and
  `audio/GuidanceAudioPlayer.kt` — the real, unmodified files — compile without error against the
  real `io/PacketMuxer.kt`, `io/PacketQueue.kt`, `io/LocalPacketLog.kt`, and `wire/Protocol.kt`.
- The exact three lines added to `capture/CaptureController.kt` (reproduced verbatim in
  `CaptureControllerIntegrationCheck.kt`, not retyped from memory) use correct argument types and
  order against the real `AudioPlaybackServer`/`GuidanceAudioPlayer` constructors.
- No syntax errors, no type mismatches, no unresolved references, anywhere in this session's
  additions.

## What this does not prove

- That `stubs/` correctly models real Android behavior. It models real Android *signatures* —
  method names, parameter types, return types — copied carefully, but the bodies are fakes (e.g.
  `MediaPlayer.start()` just flips a boolean). A real `MediaPlayer` talks to the OS audio stack;
  this one does nothing.
- That a Gradle build succeeds. This bypasses Gradle, the Android Gradle Plugin, manifest
  merging, resource processing, build variants, and R8 entirely — any of which could still
  surface a real problem this check can't see.
- That wireless mode works over real Wi-Fi, that audio actually plays through a speaker, that the
  foreground-service lifecycle interacts correctly with these new servers in practice, or
  anything else that needs a real device to answer. It doesn't, and nothing on the AI-assisted
  side of this repo's development ever could.

## Reproducing this

```bash
# 1. A plain Kotlin compiler (not Android Studio, not the Android SDK):
curl -sL -o kotlinc.zip \
  https://github.com/JetBrains/kotlin/releases/download/v2.0.20/kotlin-compiler-2.0.20.zip
unzip -q kotlinc.zip

# 2. Compile the stubs:
./kotlinc/bin/kotlinc \
  verification/kotlin_compile_check/stubs/android/util/Log.kt \
  verification/kotlin_compile_check/stubs/android/content/Context.kt \
  verification/kotlin_compile_check/stubs/android/media/AudioAttributes.kt \
  verification/kotlin_compile_check/stubs/android/media/MediaPlayer.kt \
  verification/kotlin_compile_check/stubs/android/os/SystemClock.kt \
  -d stubs_out.jar

# 3. Compile the real code against them:
BASE=android/app/src/main/kotlin/com/blindnav/blind_sensor_bridge
./kotlinc/bin/kotlinc -cp stubs_out.jar \
  "$BASE/wire/Protocol.kt" "$BASE/io/PacketQueue.kt" "$BASE/io/LocalPacketLog.kt" \
  "$BASE/io/PacketMuxer.kt" "$BASE/net/WirelessConfig.kt" "$BASE/net/TcpPacketServer.kt" \
  "$BASE/audio/AudioPlaybackServer.kt" "$BASE/audio/GuidanceAudioPlayer.kt" \
  verification/kotlin_compile_check/CaptureControllerIntegrationCheck.kt \
  -d out.jar
# Clean exit, no output -> it compiled.
```

## Extending this

The rest of the app (`capture/`) uses a much larger, genuinely deep Android surface — full
Camera2, Sensor, Location, and foreground-service APIs. That code was already extensively
hardware-verified (see the main README's verification table) before this check existed, so it
wasn't re-stubbed here — the point of this harness was covering this session's *new*, previously
*un*verified code, not re-proving already-proven code. Stubbing the rest would follow the same
pattern above: real signatures, fake bodies, one file per Android class actually referenced.
