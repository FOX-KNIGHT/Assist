"""ADMIN-06: an operator requests; LOCAL PERCEPTION decides.

`admin_app` was deliberately read-only, and ADMIN-01 records why: "It sends no commands, so a
mistaken or compromised operator session cannot steer the person it is watching." Adding a command
channel removes that guarantee, so the guarantee has to be replaced by something stronger than a
promise. These tests are that something.

The asymmetry that justifies the design: an operator is looking at a feed that is at best ~100 ms
old over a link that may be far worse, and cannot see what the depth model sees on THIS frame. So
"is it safe to step right" is never the operator's question to answer.

There is deliberately no force flag, no override-the-override, and no free-text field.
"""
import pytest

import guidance
from guidance import GuidanceChannel, arbitrate, parse_command

NOW = 1000.0


def cmd(ctype, **kw):
    payload = {"type": ctype, "command_id": kw.pop("command_id", f"c-{ctype}")}
    payload.update(kw)
    c, err = parse_command(payload, session_id=kw.get("session_id"), now=NOW)
    assert err is None, err
    return c


def obstacle(*, lateral, depth, threat=3, label="car"):
    return {"label": label, "lateral_m": lateral, "depth_m": depth, "hazard_level": threat}


class TestLocalSafetyHasFinalAuthority:
    """PART 10. The mandatory one."""

    def test_move_forward_is_refused_when_something_blocks_the_path(self):
        res = arbitrate(cmd(guidance.MOVE_FORWARD),
                        [obstacle(lateral=0.0, depth=1.0)], now=NOW)
        assert res["outcome"] == guidance.SAFETY_OVERRIDE

    def test_turn_right_is_refused_when_the_hazard_is_on_the_right(self):
        res = arbitrate(cmd(guidance.TURN_RIGHT),
                        [obstacle(lateral=0.6, depth=1.0)], now=NOW)
        assert res["outcome"] == guidance.SAFETY_OVERRIDE
        assert res["blocked_by"]["label"] == "car"

    def test_turn_left_is_allowed_when_the_hazard_is_on_the_right(self):
        """The override must be directional, not a blanket refusal — otherwise any hazard
        anywhere would make the operator useless exactly when they are most needed."""
        res = arbitrate(cmd(guidance.TURN_LEFT),
                        [obstacle(lateral=0.6, depth=1.0)], now=NOW)
        assert res["outcome"] == guidance.ACCEPTED

    def test_the_user_is_told_to_stop_not_merely_left_uninformed(self):
        """Silently dropping the instruction leaves them walking into the thing perception just
        found. The override SPEAKS."""
        res = arbitrate(cmd(guidance.MOVE_FORWARD),
                        [obstacle(lateral=0.0, depth=0.8)], now=NOW)
        assert res["speak"] == "Stop."

    def test_a_critical_threat_blocks_even_when_it_is_not_close(self):
        res = arbitrate(cmd(guidance.MOVE_FORWARD),
                        [obstacle(lateral=0.0, depth=8.0, threat=3)], now=NOW)
        assert res["outcome"] == guidance.SAFETY_OVERRIDE

    def test_a_distant_low_threat_object_does_not_block(self):
        res = arbitrate(cmd(guidance.MOVE_FORWARD),
                        [obstacle(lateral=0.0, depth=9.0, threat=1)], now=NOW)
        assert res["outcome"] == guidance.ACCEPTED

    def test_there_is_no_force_flag(self):
        """An operator must not be able to insist. Pinned as source, because the absence of a
        feature is exactly what a later 'helpful' change would add back."""
        from pathlib import Path
        src = (Path(__file__).resolve().parents[1] / "guidance.py").read_text(encoding="utf-8")
        for word in ("force", "override_safety", "bypass"):
            assert f'"{word}"' not in src and f"'{word}'" not in src

    def test_stop_is_never_refused(self):
        """STOP can only reduce exposure. A safety system that overrode 'stop' because it
        disagreed would be indefensible."""
        res = arbitrate(cmd(guidance.STOP), [obstacle(lateral=0.0, depth=0.3)], now=NOW)
        assert res["outcome"] == guidance.ACCEPTED
        assert res["speak"] == guidance._SPOKEN[guidance.STOP]

    def test_cancel_is_never_refused(self):
        res = arbitrate(cmd(guidance.CANCEL), [obstacle(lateral=0.0, depth=0.3)], now=NOW)
        assert res["outcome"] == guidance.ACCEPTED

    def test_guidance_resumes_once_the_hazard_clears(self):
        blocked = arbitrate(cmd(guidance.MOVE_FORWARD),
                            [obstacle(lateral=0.0, depth=1.0)], now=NOW)
        assert blocked["outcome"] == guidance.SAFETY_OVERRIDE
        clear = arbitrate(cmd(guidance.MOVE_FORWARD), [], now=NOW)
        assert clear["outcome"] == guidance.ACCEPTED


class TestCommandsExpire:
    def test_a_stale_command_is_not_executed(self):
        """The same failure as stale speech, arriving by a different route."""
        c = cmd(guidance.MOVE_FORWARD, ttl_s=5.0)
        assert arbitrate(c, [], now=NOW + 6.0)["outcome"] == guidance.EXPIRED

    def test_a_fresh_command_is_executed(self):
        c = cmd(guidance.MOVE_FORWARD, ttl_s=5.0)
        assert arbitrate(c, [], now=NOW + 1.0)["outcome"] == guidance.ACCEPTED

    def test_ttl_is_capped(self):
        """An operator cannot grant themselves an instruction that never goes stale."""
        c = cmd(guidance.MOVE_FORWARD, ttl_s=9999.0)
        assert c.expires_ts - c.issued_ts == pytest.approx(guidance.MAX_TTL_S)


class TestValidation:
    @pytest.mark.parametrize("payload", [
        {"type": "FLY"},
        {"type": ""},
        {"type": "MOVE_FORWARD", "direction_deg": "hard right"},
        {"type": "MOVE_FORWARD", "direction_deg": 400},
        {"type": "MOVE_FORWARD", "distance_m": -3},
        {"type": "MOVE_FORWARD", "distance_m": 5000},
        {"type": "MOVE_FORWARD", "ttl_s": 0},
        {"type": "MOVE_FORWARD", "ttl_s": "soon"},
    ])
    def test_malformed_commands_are_rejected_not_coerced(self, payload):
        c, err = parse_command(payload, session_id=None, now=NOW)
        assert c is None and err

    def test_a_non_object_payload_is_rejected(self):
        c, err = parse_command("MOVE_FORWARD", session_id=None, now=NOW)
        assert c is None and err

    def test_a_command_for_another_session_is_rejected(self):
        """The worst thing to execute by accident: an instruction aimed at somebody else."""
        c, err = parse_command({"type": guidance.STOP, "session_id": "other"},
                               session_id="live", now=NOW)
        assert c is None and "session" in err

    def test_there_is_no_free_text_field(self):
        """Arbitrary operator text reaching a speech engine pointed at a blind pedestrian is a
        remote code execution problem wearing a different hat."""
        c = cmd(guidance.STOP)
        assert not hasattr(c, "text") and not hasattr(c, "message")
        assert set(guidance._SPOKEN) == guidance.COMMAND_TYPES

    def test_the_spoken_sentence_comes_from_a_fixed_table(self):
        c, _ = parse_command({"type": "STOP", "operator": "<script>alert(1)</script>"},
                             session_id=None, now=NOW)
        res = arbitrate(c, [], now=NOW)
        assert res["speak"] == "Your guide says stop."


class TestChannel:
    def test_a_duplicate_command_id_is_not_executed_twice(self):
        """Retries happen on a flaky link; speaking the same instruction twice is the cost."""
        ch = GuidanceChannel()
        first = ch.submit(cmd(guidance.STOP, command_id="x"), [], now=NOW)
        second = ch.submit(cmd(guidance.STOP, command_id="x"), [], now=NOW)
        assert first["outcome"] == guidance.ACCEPTED
        assert second["outcome"] == guidance.DUPLICATE
        assert second["speak"] is None

    def test_a_newer_command_supersedes_the_active_one(self):
        """One slot, not a queue — a backlog of remote instructions is the same failure as a
        backlog of speech."""
        ch = GuidanceChannel()
        ch.submit(cmd(guidance.MOVE_FORWARD, command_id="a"), [], now=NOW)
        ch.submit(cmd(guidance.TURN_LEFT, command_id="b"), [], now=NOW)
        assert ch.counters[guidance.SUPERSEDED] == 1
        assert ch.active.command_id == "b"

    def test_cancel_clears_the_active_command(self):
        ch = GuidanceChannel()
        ch.submit(cmd(guidance.MOVE_FORWARD, command_id="a"), [], now=NOW)
        ch.submit(cmd(guidance.CANCEL, command_id="c"), [], now=NOW)
        assert ch.active is None

    def test_an_overridden_command_does_not_become_active(self):
        ch = GuidanceChannel()
        ch.submit(cmd(guidance.MOVE_FORWARD, command_id="a"),
                  [obstacle(lateral=0.0, depth=0.5)], now=NOW)
        assert ch.active is None, "a refused instruction must not be left standing"

    def test_status_reports_counters_and_the_active_command(self):
        ch = GuidanceChannel()
        ch.submit(cmd(guidance.STOP, command_id="s"), [], now=NOW)
        st = ch.status(NOW)
        assert st["counters"][guidance.ACCEPTED] == 1
        assert st["active"]["type"] == guidance.STOP

    def test_an_expired_active_command_is_not_reported_as_active(self):
        ch = GuidanceChannel()
        ch.submit(cmd(guidance.MOVE_FORWARD, command_id="a", ttl_s=2.0), [], now=NOW)
        assert ch.status(NOW + 5.0)["active"] is None

    def test_the_log_is_bounded(self):
        ch = GuidanceChannel(history=5)
        for i in range(30):
            ch.submit(cmd(guidance.STOP, command_id=f"c{i}"), [], now=NOW)
        assert len(ch.log) <= 5


class TestNothingBlocksPerception:
    def test_arbitration_touches_no_io(self):
        """Pure logic by construction — no sockets, no TTS, no clock of its own. If this module
        ever grows an import that blocks, the frame path inherits it."""
        from pathlib import Path
        src = (Path(__file__).resolve().parents[1] / "guidance.py").read_text(encoding="utf-8")
        for banned in ("import requests", "import httpx", "import zmq", "import socket",
                       "open(", "time.sleep"):
            assert banned not in src, f"guidance.py must stay pure: found {banned!r}"

    def test_arbitrate_takes_the_clock_as_an_argument(self):
        import inspect
        assert "now" in inspect.signature(arbitrate).parameters
