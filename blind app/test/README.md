# `blind app/test/` — Flutter widget tests

Three files covering the control shell. The capture stack is Kotlin and is tested separately.

```bash
flutter test
```

| File | Covers |
|---|---|
| `widget_test.dart` | The main screen: the single readiness verdict, the intrinsics banner in all three states (REAL / DERIVED / NO INTRINSICS), start/stop |
| `ui_test.dart` | The readiness derivation in `lib/ui.dart` — split out of `main.dart` precisely so it can be tested without pumping a widget tree |
| `config_panel_test.dart` | That session-shape controls (resolution, frame rate, pixel format) **grey out during capture** while exposure controls stay live, and that sliders bound to the ranges the device reports |

---

## What the split is for

`lib/ui.dart` exists as a separate file so the readiness logic — the thing an engineer actually
needs to be correct — is testable without a widget tree. Put new reasoning there, and reserve
`widget_test.dart` for things that can only fail during layout or paint.

The config panel test matters more than it looks. Accepting a resolution change during capture and
silently ignoring it (Camera2 cannot apply one without a new session) would be worse than refusing
it, and "the control is disabled" is exactly the kind of assertion that quietly stops being true
after a refactor.

---

## The three test suites this app has, and why they are separate

| Suite | Command | Tests |
|---|---|---|
| **This one** | `flutter test` | The control shell |
| Kotlin | `cd android && ./gradlew :app:testDebugUnitTest` | `wire/Protocol.kt` framing |
| Python | `py -m unittest discover -s tests` | `receiver.py` parsing, `tools/latency.py` |

The Kotlin and Python suites assert the **same byte sequences**, written out by hand from
[`../PROTOCOL.md`](../PROTOCOL.md) — so the writer and the parser are pinned to the spec rather than
to each other. A misreading of the document would otherwise make both halves wrong in the same
direction with every test still passing.

---

## What none of them cover

**The device.** Every hardware claim in [`../README.md`](../README.md)'s verification table is
backed by a device log or an artifact inspection, never by a test in any of these three suites.

That is not a gap to be closed by adding tests. It is a property of the problem: a test can prove
the code says the right thing, and only the phone's own logcat can prove the phone did it.
