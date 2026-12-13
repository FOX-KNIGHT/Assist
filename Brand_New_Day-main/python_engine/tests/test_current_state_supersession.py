"""SAFETY-02: the six deterministic cases, exactly as specified.

The rule under test, in one line:

    Never speak an old-frame hazard when newer perception has already superseded that hazard.

And the constraint that makes it hard: doing this must NOT make the system mute. The camera runs
at 25-30 fps and speech takes 1-3 s, so "discard anything not from the newest frame" would discard
everything. Supersession therefore requires BOTH a newer perception cycle AND a changed world.
"""
import pytest

import speech_arbiter as sa
from speech_arbiter import Arbiter, SpeechEvent


def ev(text, generation, token, *, critical=False, t=100.0):
    """One assistance decision from one perception cycle."""
    return SpeechEvent(
        text,
        urgency=5 if critical else 1,
        kind=sa.CRITICAL if critical else sa.NAVIGATION,
        frame_id=generation,
        generation=generation,
        state_token=token,
        generated_ts=t,
    )


class TestOne_OldHazardDisappears:
    """Frame 1 obstacle, Frame 2 obstacle, Frame 3 path clear — with 1 and 2 delayed."""

    def test_pending_obstacle_warnings_are_discarded_once_the_path_is_clear(self):
        a = Arbiter()
        f1 = ev("Obstacle ahead.", 1, "obstacle_ahead", critical=True)
        a.observe(1, "obstacle_ahead")
        a.admit(f1)

        f2 = ev("Obstacle ahead.", 2, "obstacle_ahead", critical=True)
        a.observe(2, "obstacle_ahead")
        a.admit(f2)

        # Frame 3: the obstacle is gone.
        a.observe(3, "clear")

        assert a.should_speak(f1, 100.1)[0] is False
        assert a.should_speak(f2, 100.1)[0] is False

    def test_the_current_state_is_speakable(self):
        a = Arbiter()
        f3 = ev("Path clear.", 3, "clear")
        a.observe(3, "clear")
        a.admit(f3)
        assert a.should_speak(f3, 100.1)[0] is True


class TestTwo_HazardChanges:
    """Frame 10 person, Frame 11 vehicle, Frame 12 vehicle-critical."""

    def test_old_normal_speech_is_discarded_and_the_critical_hazard_stands(self):
        a = Arbiter()
        f10 = ev("Person ahead.", 10, "person_ahead")
        a.observe(10, "person_ahead")
        a.admit(f10)

        f12 = ev("Vehicle directly ahead.", 12, "vehicle_critical", critical=True)
        a.observe(12, "vehicle_critical")
        a.admit(f12)

        assert a.should_speak(f10, 100.1)[0] is False, "frame 10's world is gone"
        assert a.should_speak(f12, 100.1)[0] is True

    def test_the_critical_hazard_preempts_the_queue(self):
        a = Arbiter()
        queued = [ev("Person ahead.", 10, "person_ahead"),
                  ev("Vehicle ahead.", 11, "vehicle_ahead")]
        hazard = ev("Vehicle directly ahead.", 12, "vehicle_critical", critical=True)
        keep, drop = a.drop_for(hazard, queued)
        assert keep == [] and len(drop) == 2


class TestThree_HazardDisappears:
    """Frame 20 vehicle, Frame 21 vehicle gone."""

    def test_the_vehicle_warning_does_not_play_after_it_is_gone(self):
        a = Arbiter()
        f20 = ev("Vehicle ahead.", 20, "vehicle_ahead", critical=True)
        a.observe(20, "vehicle_ahead")
        a.admit(f20)

        a.observe(21, "clear")

        speak, reason = a.should_speak(f20, 100.1)
        assert speak is False
        assert "superseded" in reason, (
            "a hazard the world no longer contains is a false alarm, and false alarms are how a "
            "user learns to ignore the real one"
        )


class TestFour_RapidFrameStream:
    def test_twenty_frames_do_not_produce_twenty_utterances(self):
        a = Arbiter()
        queued = []
        for g in range(1, 21):
            e = ev(f"observation {g}", g, f"state_{g}")
            a.observe(g, f"state_{g}")
            keep, _drop = a.drop_for(e, queued)
            queued = keep + [e]
            a.admit(e)
        assert len(queued) == 1, "no historical backlog may form"
        assert queued[0].text == "observation 20"

    def test_a_steady_world_does_NOT_silence_the_system(self):
        """The muteness trap, guarded explicitly.

        Twenty cycles all reporting the same thing must leave the pending utterance speakable —
        otherwise 'discard stale audio' becomes 'say nothing', which is worse than the bug."""
        a = Arbiter()
        first = ev("Person ahead.", 1, "person_ahead")
        a.observe(1, "person_ahead")
        a.admit(first)
        for g in range(2, 21):
            a.observe(g, "person_ahead")      # world unchanged, 19 newer frames
        assert a.should_speak(first, 100.5)[0] is True


class TestFive_CriticalDuringOldSpeech:
    def test_a_current_hazard_preempts_old_normal_audio(self):
        a = Arbiter()
        old = ev("Person on your left.", 30, "person_left")
        a.observe(30, "person_left")
        a.admit(old)

        hazard = ev("Vehicle directly ahead.", 31, "vehicle_critical", critical=True)
        a.observe(31, "vehicle_critical")
        keep, drop = a.drop_for(hazard, [old])

        assert old in drop
        assert hazard.preempts is True
        assert a.should_speak(old, 100.1)[0] is False


class TestSix_TwoDifferentCurrentHazards:
    def test_two_hazards_from_the_same_cycle_are_both_kept(self):
        """Same generation means neither is newer, so neither supersedes the other."""
        a = Arbiter()
        a.observe(40, "vehicle_and_drop")
        h1 = ev("Vehicle ahead.", 40, "vehicle_and_drop", critical=True)
        h2 = ev("Drop to your right.", 40, "vehicle_and_drop", critical=True)
        a.admit(h1)
        a.admit(h2)

        assert a.should_speak(h1, 100.1)[0] is True
        assert a.should_speak(h2, 100.1)[0] is True

        keep, drop = a.drop_for(h2, [h1])
        assert h1 in keep, "genuinely different current hazards must not be deduplicated"
        assert drop == []

    def test_similar_text_is_not_used_to_deduplicate(self):
        a = Arbiter()
        a.observe(41, "two_vehicles")
        left = ev("Vehicle ahead.", 41, "two_vehicles", critical=True)
        right = ev("Vehicle ahead.", 41, "two_vehicles", critical=True)
        keep, drop = a.drop_for(right, [left])
        assert left in keep and drop == []


class TestTheConjunctionIsLoadBearing:
    """Both halves of the rule, isolated."""

    def test_a_newer_cycle_with_an_unchanged_world_does_not_supersede(self):
        a = Arbiter()
        e = ev("Person ahead.", 5, "person_ahead")
        a.observe(5, "person_ahead")
        a.admit(e)
        a.observe(50, "person_ahead")
        assert a.superseded(e) is False

    def test_a_changed_world_at_the_same_cycle_does_not_supersede(self):
        a = Arbiter()
        e = ev("Person ahead.", 5, "person_ahead")
        a.observe(5, "clear")           # same generation, different token
        assert a.superseded(e) is False

    def test_newer_cycle_plus_changed_world_supersedes(self):
        a = Arbiter()
        e = ev("Person ahead.", 5, "person_ahead")
        a.observe(6, "clear")
        assert a.superseded(e) is True

    def test_events_without_provenance_fall_back_and_are_never_silently_dropped(self):
        a = Arbiter()
        e = SpeechEvent("Stop.", urgency=5, kind=sa.CRITICAL)   # no generation
        a.observe(99, "clear")
        assert a.superseded(e) is False
