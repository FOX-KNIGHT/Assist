# `admin_app/lib/` — the caregiver app's Dart source

Five files, 2686 lines. The split is deliberate: everything with reasoning worth testing lives
outside the widget tree, so it can be tested without pumping one.

| File | Lines | What it owns |
|---|---|---|
| `main.dart` | 1767 | The app shell, the map, the draggable sheet, every widget. |
| `telemetry.dart` | 364 | The link to the orchestrator. **No Flutter in it.** |
| `spatial.dart` | 338 | The operator's aerial view of what is around the user. |
| `guidance.dart` | 173 | Sending an operator instruction, and being honest about what happened to it. |
| `geo.dart` | 44 | Geographic helpers that must stay honest about scale. |

---

## `telemetry.dart` — where the position actually comes from

Kept free of widgets deliberately: fix ageing, reconnect backoff and the honest absence of
unreported fields are the parts worth testing, and they should be testable without a widget tree.

```
blind user's phone (GNSS chip)
  -> the sensor-bridge Android app, as a PROTOCOL.md type-2 packet
  -> USB, via `adb forward tcp:9100 -> phone:9000`
  -> laptop: bridges/phone_bridge_process.py, republished on ZMQ :5560
  -> laptop: main.py poll_phone_streams() -> manager.last_gps_fix
  -> laptop: rust_heartbeat_loop -> /ws/telemetry
  -> THIS APP, over Wi-Fi
```

The position **originates** on the assisted person's phone; this app **fetches** it from the
laptop. **The laptop is a mandatory relay.** If it is off, or the phone is unplugged from it, or
this device is not on the same LAN, there is no location — however healthy the phone is.

Two rules this file enforces:

- **Fix age counts from the last time the *coordinates changed*, not from packet arrival.** The
  engine's heartbeat republishes the last known fix every ~2 s regardless, so stamping on arrival
  would make a frozen GNSS look permanently live.
- **Every unreported field stays nullable end to end.** A bearing of `0.0` is a claim of due north
  the phone never made. The UI renders `n/r`, never `0`.

## `spatial.dart` — the aerial view (ADMIN-05)

**This is the core of the admin product, and it is not a street map with a dot on it.** The map
answers "where in the city is she"; this answers "what is around her right now, and which way is
it". Only the second is operational.

Data path: `phone camera → YOLO11s → tracker → per-object depth_m (forward) and lateral_m
(sideways), in metres, in the user's own frame → the spatial block on /ws/telemetry`. Real
measurements from the existing pipeline. **No LiDAR is claimed, no SLAM is claimed, and no point
cloud is invented.**

The honesty rule this file exists to enforce: a clean diagram is far more persuasive than a
sentence, so anything the engine could not measure must **look** unmeasured.

| Kind | Meaning | Drawn as |
|---|---|---|
| `measured` | Real intrinsics **and** a known object height | A solid marker at a position |
| `assumed` | Real intrinsics, but the height came from the table fallback | **Hollow** — this is the class of number that once turned a toothbrush into an 11-metre hazard |
| `relative` | Depth model only, no metric scale | Direction without a distance |

## `guidance.dart` — ADMIN-06

**The operator does not command the user. They make a request, and local perception on the phone
decides whether the user hears it.** An operator is looking at a feed at best ~100 ms old, over a
link that may be much worse, and cannot see what the depth model sees on the current frame — so
"is it safe to step right" is not their question to answer.

So this UI must never show a sent command as "done". It shows what the engine actually decided,
including `safetyOverride`, **which is a normal and correct outcome rather than an error**.

The command vocabulary is a closed enum mirroring `guidance.py`:
`turnLeft, turnRight, moveForward, stop, waypoint, cancel`. There is deliberately **no free-text
option** — arbitrary operator text reaching a speech engine pointed at a blind pedestrian is a
remote-code-execution problem wearing a different hat.

## `geo.dart` — the accuracy circle

The one element on the map carrying a claim about the real world, so it cannot be drawn in pixels.

maplibre's `CircleLayer` takes a **pixel** radius, which looks right at one zoom level and lies at
every other — a 100 m fix would shrink to a dot as the operator zoomed out, exactly when they most
need to see how uncertain it is. `ringForRadius()` builds a real closed polygon in geographic
coordinates, 48 segments, using a mean Earth radius of 6,371,008.8 m.

**The longitude step is divided by `cos(latitude)`**, because a degree of longitude shrinks toward
the poles. Omitting that draws an ellipse that is too narrow, and the error grows with latitude —
invisible in testing near the equator, obvious in Europe.

## `main.dart` — the shell

Modelled on Apple's Find My: a full-bleed map running edge to edge under the status bar, with every
control floating above it on translucent blurred material, and a grabber-topped draggable sheet with
snap points so the same screen can be "mostly map" or "mostly numbers" without a mode switch. True
black ground, layered system greys, the iOS system accent palette, selection haptics, and one motion
curve for the whole app. San Francisco is not licensable here, so the type is tuned in weight and
letter-spacing instead.

**Read-only, by design.** The app has no command surface beyond the arbitrated guidance request
above. A guardian session left open on an unlocked phone cannot steer the person it is watching.

---

## Two render bugs that only a running device found

Both were in the fix-age tile, both were **render** failures, and `flutter analyze` plus the unit
tests passed straight through both.

1. **A non-uniform border under a `borderRadius` does not paint.** The tile was the only one with a
   3 px severity stripe against 1 px elsewhere, and `BoxDecoration` requires a uniform border when a
   radius is set. It rendered as an empty box.
2. **The first fix was worse.** Replacing the stripe with `Row(crossAxisAlignment: stretch)` inside
   a Column is a circular constraint — the Row's height comes from its children while `stretch`
   tells the children to fill the Row. It laid out to nothing and blanked the **entire panel**, not
   just the tile. `IntrinsicHeight` gives the Row a real height first.

`test/widget_test.dart` is a real regression test for this, not a hopeful one: removing
`IntrinsicHeight` makes it fail, restoring it makes all the tests pass. **The height assertion
matters as much as the text one** — a zero-height tile is present in the widget tree and `find`s
perfectly well.

---

## Upgrade notes

- **Add the aerial view to the web panel too.** `../../Brand_New_Day-main/admin_panel/` renders the
  map but not `spatial.dart`'s view, and the two surfaces should not disagree about what a caregiver
  can see.
- **The LAN-only constraint is architectural.** Making this work from another building needs a relay
  server, an account system and TLS — not a settings change. Keep saying so.
- **Surface frame age alongside fix age.** Fix age answers "how old is the position"; frame age
  answers "how old is the scene the guidance was computed from", and that is the open latency issue
  in the master README §4.3.
