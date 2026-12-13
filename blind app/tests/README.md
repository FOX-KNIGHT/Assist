# `blind app/tests/` — laptop-side Python tests

Tests for `../receiver.py` and `../tools/latency.py`. Python's `unittest`, not pytest.

```bash
py -m unittest discover -s tests
```

| File | Covers |
|---|---|
| `test_receiver.py` | The `PROTOCOL.md` parser: 13-byte `<BQI` framing, all eight packet types, IMU batch decode including the 21-vs-25-byte sample split, GPS NaN handling, I420 dimensions, replay |
| `test_latency.py` | The latency harness: nearest-rank percentiles, the half-frame sampling-bias correction, and the "below 100 samples the p99 is not meaningful" guard |
| `test_wireless_auth.py` | The wireless-mode shared-secret handshake |

---

## Why these are pinned to the spec, not to each other

These assert framing against **byte sequences written out by hand from `../PROTOCOL.md`**, and the
Kotlin suite (`cd ../android && ./gradlew :app:testDebugUnitTest`) asserts the **same** sequences.

That matters. If the writer and the parser were only tested against each other, a misreading of the
spec would make both halves wrong in the same direction and every test would still pass. Pinning
both to hand-written bytes taken from the document is what makes the pair meaningful.

The same reasoning is why `Brand_New_Day-main/python_engine/bridges/phone_bridge_process.py`
imports this repo's `receiver.py` rather than vendoring a copy — a vendored parser is a second
interpretation of the spec, waiting to drift.

## What they do not cover

Replay and live capture go through the same decode and dispatch code, so downstream algorithm code
cannot tell them apart — but **nothing here exercises the phone**. Every phone-side claim in
`../README.md` is backed by a device log or an artifact inspection, and the reason is recorded in
that file: for a full session the laptop logged `link UP`, counted clips delivered, and the user
heard nothing, because the installed APK contained no audio server at all.

`test_wireless_auth.py` covers the handshake logic. **Wireless mode itself is unverified on device.**

## Upgrade notes

- **Property-based framing tests.** `hypothesis` over packet type, length and payload would cover
  the boundary cases — zero-length payloads, maximum lengths, a frame truncated mid-header — more
  thoroughly than hand-written vectors, while keeping those vectors as the spec anchor.
- **A fuzz corpus for `receiver.py`.** It parses bytes off a socket; a malformed length field should
  be rejected, not trusted into an allocation.
