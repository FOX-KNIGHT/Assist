# `admin_app/test/` — the caregiver app's tests

Five files, 723 lines, **17 tests** at the last documented run.

```bash
flutter test
```

| File | Lines | Covers |
|---|---|---|
| `telemetry_test.dart` | 139 | The `/ws/telemetry` client: parse, reconnect backoff, link-state transitions, and that unreported fields stay **null** rather than becoming `0` |
| `freshness_test.dart` | 65 | Fix ageing — that age counts from the last time the **coordinates changed**, not from packet arrival, so the engine's ~2 s heartbeat cannot make a frozen GNSS look permanently live |
| `merge_test.dart` | 180 | Merging successive telemetry frames without letting a later frame that omits a field erase a value the earlier one carried |
| `spatial_test.dart` | 232 | ADMIN-05: the aerial view's `measured` / `assumed` / `relative` depth kinds, and that an unmeasured object is never rendered as a measured one |
| `widget_test.dart` | 107 | The fix-age tile, as a **real** regression test for two render bugs |

---

## `widget_test.dart` is the one worth reading

Two bugs in the fix-age tile were **render** failures that `flutter analyze` and every other test in
this directory passed straight through:

1. A non-uniform border under a `borderRadius` does not paint — `BoxDecoration` requires a uniform
   border when a radius is set. The tile rendered as an empty box.
2. `Row(crossAxisAlignment: stretch)` inside a Column is a circular constraint: the Row's height
   comes from its children while `stretch` tells the children to fill the Row. It laid out to
   nothing and blanked the **entire panel**. `IntrinsicHeight` gives the Row a real height first.

This test is a genuine regression gate: **remove `IntrinsicHeight` and it fails; restore it and
everything passes.**

**The height assertion matters as much as the text one.** A zero-height tile is present in the
widget tree and `find.text(...)` locates it perfectly well — so a test that only checks for the
presence of text would pass on a completely invisible panel. Assert geometry, not just presence.

---

## What these tests cannot tell you

The same limitation the engine's suite has, stated here too: these run against a widget tree and a
fake socket. They cannot tell you that the map is showing the person's **true** position rather
than a plausible one, and they cannot tell you that a release APK renders at all — R8 breaks
MapLibre's platform view and the map goes black with no visible error (see
`../android/app/build.gradle.kts`, where `isMinifyEnabled = false` and the reason are recorded).

Verify a release build **on a device**, not in this directory.

## Adding a test

Put reasoning in `lib/telemetry.dart`, `lib/spatial.dart`, `lib/guidance.dart` or `lib/geo.dart` —
none of which import Flutter widgets — so it can be tested without pumping a tree. Reserve
`widget_test.dart` for things that can only fail during layout or paint.
