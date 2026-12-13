# Guardian — admin app

Live location for an assisted user, for a sighted guardian. One Flutter codebase, two targets.

> **Sub-directory detail:** [`lib/`](lib/README.md) — what each Dart file owns and the honesty rules
> it enforces · [`test/`](test/README.md) — the 17 tests and what they cannot tell you ·
> [`android/`](android/README.md) — the two build workarounds that are load-bearing.
>
> **Whole-system view:** [`../PROJECT_MASTER_README.md`](../PROJECT_MASTER_README.md).
>
> The zero-install web counterpart to this app is
> [`../Brand_New_Day-main/admin_panel/`](../Brand_New_Day-main/admin_panel/README.md), served at
> `http://<laptop-LAN-IP>:8000/admin`. Same data, same rules; one is a URL and the other is an APK.
> A built release APK sits at `../BlindAssistantAdmin.apk`.

```bash
flutter run -d chrome          # web
flutter build web --release    # -> build/web
flutter build apk --release    # -> build/app/outputs/flutter-apk/app-release.apk  (47.8 MB)
flutter test                   # 7 tests
```

## Where the location actually comes from

This matters more than it looks, because the app is **not** talking to the assisted person's
phone:

```
assisted person's phone (GNSS chip)
  -> sensor-bridge Android app, PROTOCOL.md type-2 packet
  -> USB:  adb forward tcp:9100 -> phone:9000
  -> LAPTOP: bridges/phone_bridge_process.py  -> ZMQ :5560
  -> LAPTOP: main.py poll_phone_streams()     -> manager.last_gps_fix
  -> LAPTOP: rust_heartbeat_loop              -> /ws/telemetry
  -> THIS APP, over Wi-Fi
```

The position **originates** on the assisted person's phone. This app **fetches** it from the
laptop. The laptop is a mandatory relay, so all of these break the location entirely:

- the laptop is off, asleep, or the engine is not running;
- the phone is unplugged from the laptop, or capture is not started in the bridge app;
- this device is not on the same network as the laptop.

There is no cloud and no internet path. Guardian and laptop must be on the same LAN. Making this
work from another building is a different architecture (a relay server, an account system, and
TLS), not a settings change.

## Setup

1. On the laptop: `ipconfig`, take the Wi-Fi adapter's IPv4 address.
2. In the app: enter `<that-ip>:8000` and the `DASHBOARD_API_KEY` from the engine's `.env`.

Both are remembered on the device. The key is stored locally and sent only to that engine.

## What it shows

- Position with the accuracy circle the phone actually reported, at true scale.
- **Fix age**, as the lead metric — see below.
- Breadcrumb trail, speed, heading, motion state, battery.
- A banner when the governance tier dispatches an emergency.

## Two things it deliberately will not do

**It will not pretend a fix is fresh.** Age counts from the last time the *coordinates changed*,
not from when a packet arrived — the engine's heartbeat republishes the last known fix every ~2 s
regardless, so stamping on arrival would make a frozen GNSS look permanently live. Past 30 s the
marker dims but is never removed: last-known-position is exactly what a guardian needs when a link
drops.

**It will not invent precision.** A phone GNSS fix is ~3-5 m at best and much worse indoors — the
recording used to build this reported 100 m. Fields the phone did not report show as `n/r`, never
as `0`.

## Read-only, on purpose

The app has no command surface. A guardian session left open on an unlocked phone cannot steer
the person it is watching.

## Two bugs that only a running device found

Both were in the fix-age tile, both were RENDER failures, and `flutter analyze` plus the unit
tests passed straight through both of them.

1. **A non-uniform border under a `borderRadius` does not paint.** The tile was the only one with
   a 3px severity stripe against 1px elsewhere, and `BoxDecoration` requires a uniform border when
   a radius is set. It rendered as an empty box.
2. **The first fix was worse.** Replacing the stripe with `Row(crossAxisAlignment: stretch)` inside
   a Column is a circular constraint — the Row's height comes from its children while `stretch`
   tells the children to fill the Row. It laid out to nothing and blanked the **entire panel**,
   not just the tile. `IntrinsicHeight` gives the Row a real height first.

`test/widget_test.dart` now covers this, and it is a real regression test rather than a hopeful
one: removing `IntrinsicHeight` makes it fail, restoring it makes all 13 pass. The height
assertion matters as much as the text one — a zero-height tile is present in the tree and finds
its own text while being invisible, so `find.text` alone would not have caught it. The tests pump
the tile inside a **Column**, because an unbounded height is the constraint the real panel imposes
and the one the bug died under.

## Running it on an emulator

```bash
flutter build apk --debug
adb install -r build/app/outputs/flutter-apk/app-debug.apk
adb shell am start -n com.blindnav.guardian_admin/.MainActivity
```

Enter `10.0.2.2:8000` as the engine address. Inside an Android emulator `127.0.0.1` is the
emulator itself; `10.0.2.2` is the host laptop. The app says so in its own hint text.

Verified on `emulator-5554` (Android 17, API 37) against the live engine: connected, map centred
on the recorded fix, 100 m accuracy circle at true scale, fix age ageing amber past 10 s, and
`speed`/`heading` showing `n/r` because the phone did not report them.

## 3D buildings

The map is MapLibre GL with **vector** tiles, tilted to 55 degrees. Raster tiles — what this used
first — are flat pictures with the building outlines painted into the image, carrying no height,
so no amount of camera tilt makes them stand up. 3D needs vector tiles plus a renderer that can
extrude them.

Tiles come from [OpenFreeMap](https://openfreemap.org)'s Liberty style: the fill-extrusion layer
is already configured against OSM `building:levels`/`height`, and it needs **no API key, no
account and no billing** — which matters for something a guardian installs on their own phone.

Two details that are load-bearing:

- **The accuracy circle is a geographic polygon, not a `CircleLayer`.** maplibre's `CircleLayer`
  takes a radius in PIXELS, which looks right at one zoom and lies at every other — a 100 m fix
  would shrink to a dot as the operator zoomed out, exactly when they most need to see the
  uncertainty. `lib/geo.dart` builds a real ring in metres, and its longitude step is divided by
  cos(latitude) or the circle draws as an ellipse that gets worse the further from the equator.
- **Follow releases on `apiGesture` only.** The camera-move event fires for our own programmatic
  moves too, so reacting to it generally would make follow switch itself off the instant it
  moved the camera.

### Android build note

`maplibre_android` 0.3.6 applies `org.jlleitschuh.gradle.ktlint` in its own Gradle file with no
version, which Gradle cannot resolve — the build fails before compiling any of our code. It is a
packaging defect in that package. `android/settings.gradle.kts` supplies the version from our
side rather than patching the pub cache, which would be machine-local and lost on the next cache
clean.

## Testing without a phone

```bash
python tools/fake_gps_publisher.py             # walks a 60 m loop, 1 fix/s
python tools/fake_gps_publisher.py --static    # stationary, to watch fix age go stale
python tools/fake_gps_publisher.py --no-bearing  # omitted fields, to check "n/r" not "0"
```

It publishes real PROTOCOL.md type-2 packets onto the bridge's own ZMQ endpoint, so the whole
chain is exercised — not just the map widget. It is also the only way to see the follow camera
and the breadcrumb trail work, because both need a position that MOVES and `walk.bin` carries
~17 fixes across nine minutes from a stationary desk.

It is not a substitute for the handset: it emits perfect fixes at a perfect cadence, which is the
one thing a real phone GNSS never does.
