"""LOG-01 / LOG-02: every language's logs actually reach the dashboard.

The requirement is "real-time execution logs from all languages (Rust, Julia, Python) displayed
properly". Two separate defects broke that for Julia specifically, by two unrelated routes, and
both were found by running the stack rather than reading it:

  LOG-01  `bridge.jl` never flushed stdout. Julia block-buffers when redirected, and the bridge
          is a server that never exits, so `logs/julia.log` stayed 0 bytes for the whole run.
          Fixed in bridge.jl; covered by test_julia_bridge_flushes_its_log below.

  LOG-02  Even once the file had content, Julia logs 3 lines at startup and nothing after, while
          Rust emits ~5 lines every 5 s. The 500-entry global ring buffer filled with Rust poll
          chatter and evicted Julia within minutes. Measured on the live stack: a fresh client
          received 294 rust + 224 python + **0 julia**.
"""

import io
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

os.environ.setdefault("IPC_SECRET", "loghubtest")
os.environ.setdefault("DASHBOARD_API_KEY", "loghubtest")

import main  # noqa: E402


@pytest.fixture
def hub():
    return main.SystemLogHub()


class TestPerSourceRetention:
    """LOG-02."""

    def test_a_quiet_source_survives_a_noisy_one(self, hub):
        """The exact production scenario: Julia says three things at startup, Rust then talks for
        an hour. Julia must still be visible to a dashboard opened at the end of that hour."""
        hub.append("julia", "[Julia ZMQ] JIT warm in 279.0 ms.")
        hub.append("julia", "[Julia ZMQ] Physics Bridge Active on port 5555.")
        hub.append("julia", "[JULIA-PHYSICS] WARNING: trailer swing encroaching sidewalk!")

        # Rust's real cadence: five lines per 5 s poll. Twenty times the global buffer's capacity.
        for cycle in range(2000):
            hub.append("rust", "[Rust-POLL] Checking system health...")
            hub.append("rust", "[Rust-POLL] Motion state: unknown")
            hub.append("rust", "[Rust-BFT] Swarm Arbitration complete: Threat Verified.")
            hub.append("rust", f"[Rust-POLL] cycle {cycle}")
            hub.append("rust", "")

        replayed = hub.recent()
        julia = [e for e in replayed if e["source"] == "julia"]
        assert len(julia) == 3, (
            f"Julia was starved out of the replay by Rust: {len(julia)} of 3 lines survived. "
            f"Sources present: {sorted({e['source'] for e in replayed})}")
        assert any("JIT warm" in e["line"] for e in julia)

    def test_the_global_ring_buffer_is_still_bounded(self, hub):
        """The floor must not become an unbounded leak on a process that runs for hours."""
        for i in range(10_000):
            hub.append("rust", f"line {i}")
        assert len(hub.history) == hub.MAX_HISTORY
        assert len(hub._per_source["rust"]) == hub.PER_SOURCE_HISTORY

    def test_replay_is_bounded_across_many_sources(self, hub):
        for source in ("rust", "julia", "python", "phone_bridge", "face_recognition",
                       "mic_listener"):
            for i in range(500):
                hub.append(source, f"{source} {i}")
        replayed = hub.recent()
        ceiling = hub.MAX_HISTORY + 6 * hub.PER_SOURCE_HISTORY
        assert len(replayed) <= ceiling

    def test_replay_is_in_emission_order_with_no_duplicates(self, hub):
        """The dashboard dedups on `seq`; an out-of-order or duplicated replay would render the
        console out of sequence or drop live lines that collide with replayed ones."""
        for i in range(400):
            hub.append("julia" if i % 50 == 0 else "rust", f"line {i}")
        seqs = [e["seq"] for e in hub.recent()]
        assert seqs == sorted(seqs)
        assert len(seqs) == len(set(seqs))

    def test_every_replayed_entry_carries_a_level(self, hub):
        """UI-02 depends on this: the dashboard colours and filters on `level`, and an entry
        without one renders grey at INFO and is invisible to the ERROR filter."""
        hub.append("rust", "[Rust] everything is fine")
        hub.append("julia", "ERROR: something exploded")
        hub.append("python", "WARNING: degraded mode")
        levels = {e["level"] for e in hub.recent()}
        assert None not in levels
        assert levels <= {"INFO", "WARN", "ERROR"}

    def test_severity_classification_is_actually_applied(self, hub):
        hub.append("julia", "ERROR: physics bridge exploded")
        hub.append("rust", "[Rust] warning: thermal high")
        hub.append("python", "[VISION] all good")
        by_line = {e["line"]: e["level"] for e in hub.recent()}
        assert by_line["ERROR: physics bridge exploded"] == "ERROR"
        assert by_line["[Rust] warning: thermal high"] == "WARN"
        assert by_line["[VISION] all good"] == "INFO"

    def test_a_source_appearing_mid_run_needs_no_registration(self, hub):
        """The face-recognition sidecar starts later than the rest; it must not need a code
        change to become visible."""
        hub.append("face_recognition", "[FACE] sidecar online")
        assert any(e["source"] == "face_recognition" for e in hub.recent())


class TestJuliaFlush:
    """LOG-01. Asserted against the real bridge.jl, because the bug was the *absence* of a call."""

    @staticmethod
    def _bridge_source():
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "..", "..", "services", "julia_physics", "bridge.jl")
        return io.open(os.path.abspath(path), encoding="utf-8").read()

    def test_julia_bridge_flushes_its_log(self):
        source = self._bridge_source()
        assert "flush(stdout)" in source, (
            "bridge.jl must flush stdout: Julia block-buffers when redirected and this process "
            "never exits, so logs/julia.log stays empty for the entire run and the dashboard "
            "shows no Julia output at all")

    def test_no_bare_println_bypasses_the_flushing_helper(self):
        """A new bare `println` would silently reintroduce LOG-01 for that one line.

        `println(parts...)` is excluded because that is `log_line`'s own body — the one call that
        is *supposed* to be a bare println, since it is the thing the flush is attached to.
        Scanning the whole file and excluding it by its argument is more robust than trying to
        find where log_line's definition ends, which a brace-counting split gets wrong.
        """
        offenders = [ln.strip() for ln in self._bridge_source().splitlines()
                     if ln.strip().startswith("println(")
                     and ln.strip() != "println(parts...)"]
        assert not offenders, (
            f"these bypass log_line() and will not reach logs/julia.log: {offenders}")
