"""SAFETY-01: stale observations must never outrank current safety information.

The scenario these exist for, stated once:

    Frame 100  no hazard        -> "Person ahead."      (queued, synthesis takes ~2 s)
    Frame 101  vehicle appears  -> "Vehicle ahead."     (critical)

If the queue simply plays what it was handed, the user hears frame 100's world while frame 101's
vehicle is the thing about to hit them. Every test below is a variation on that.
"""
import pytest

import speech_arbiter as sa
from speech_arbiter import Arbiter, SpeechEvent


def nav(text, t=100.0, urgency=1):
    return SpeechEvent(text, urgency=urgency, kind=sa.NAVIGATION, generated_ts=t)


def crit(text, t=100.0):
    return SpeechEvent(text, urgency=5, kind=sa.CRITICAL, generated_ts=t)


def interaction(text, t=100.0):
    return SpeechEvent(text, urgency=2, kind=sa.INTERACTION, generated_ts=t)


class TestTheHeadlineScenario:
    """Frame 1 'Person ahead' / Frame 2 'Clear' / Frame 3 'Vehicle — critical'."""

    def test_a_delayed_normal_observation_is_not_spoken_once_superseded(self):
        a = Arbiter()
        f1 = nav("Person ahead.", t=100.0)
        a.admit(f1)

        f2 = nav("Clear.", t=100.2)
        a.admit(f2)

        speak, reason = a.should_speak(f1, now=100.3)
        assert speak is False
        assert "superseded" in reason
        assert a.stats()["dropped_superseded"] == 1

    def test_the_newest_observation_is_the_one_that_speaks(self):
        a = Arbiter()
        f1, f2 = nav("Person ahead.", 100.0), nav("Clear.", 100.2)
        a.admit(f1)
        a.admit(f2)
        assert a.should_speak(f2, now=100.3)[0] is True

    def test_a_critical_hazard_clears_queued_normal_speech_out_of_its_way(self):
        a = Arbiter()
        queued = [nav("Person slightly to your left.", 100.0), nav("Clear.", 100.2)]
        for e in queued:
            a.admit(e)

        hazard = crit("Vehicle directly ahead.", t=100.4)
        keep, drop = a.drop_for(hazard, queued)

        assert keep == [], "no routine description may sit in front of a hazard"
        assert len(drop) == 2
        assert a.stats()["preemptions"] == 1

    def test_a_critical_hazard_without_provenance_is_not_discarded(self):
        """The no-provenance fallback: with no `generation`, the arbiter cannot know whether the
        world has changed, so it must not guess. Once perception state IS supplied, a hazard the
        world no longer contains IS superseded — see test_current_state_supersession.py, which is
        the stricter regime this system now runs in."""
        a = Arbiter()
        h1 = crit("Vehicle ahead.", t=100.0)
        a.admit(h1)
        h2 = crit("Bollard ahead.", t=100.3)
        a.admit(h2)
        assert a.superseded(h1) is False
        assert a.should_speak(h1, now=100.4)[0] is True


class TestBacklogCannotForm:
    def test_only_one_navigation_observation_is_ever_pending(self):
        """§6: the objective is not to narrate everything the camera saw."""
        a = Arbiter()
        queued = []
        for i in range(10):
            e = nav(f"observation {i}", t=100.0 + i * 0.1)
            keep, _drop = a.drop_for(e, queued)
            queued = keep + [e]
            a.admit(e)
        assert len(queued) == 1
        assert queued[0].text == "observation 9"

    def test_a_superseded_item_is_dropped_not_reordered(self):
        a = Arbiter()
        old = nav("Person ahead.", 100.0)
        new = nav("Clear.", 100.2)
        a.admit(old)
        a.admit(new)
        keep, drop = a.drop_for(new, [old])
        assert old in drop
        assert old not in keep, "an old observation must not become next in line"


class TestPriorityOrder:
    def test_a_hazard_does_not_discard_the_answer_to_a_user_question(self):
        """The user asked something and is waiting; that is not routine chatter."""
        a = Arbiter()
        q = interaction("The door is on your right.", 100.0)
        keep, drop = a.drop_for(crit("Vehicle ahead.", 100.1), [q])
        assert q in keep
        assert drop == []

    def test_routine_speech_does_not_preempt_anything(self):
        a = Arbiter()
        h = crit("Vehicle ahead.", 100.0)
        keep, drop = a.drop_for(nav("Person ahead.", 100.1), [h])
        assert h in keep and drop == []

    def test_non_speech_control_items_are_never_dropped(self):
        """A voice-profile change is not speech; dropping one leaves the engine permanently out of
        sync with what the user asked for."""
        a = Arbiter()
        profile = {"__profile_change__": True, "rate": 150}
        keep, drop = a.drop_for(crit("Vehicle ahead.", 100.0), [profile, nav("x", 100.0)])
        assert profile in keep
        assert len(drop) == 1


class TestExpiry:
    def test_a_routine_observation_expires_on_its_own(self):
        a = Arbiter()
        e = nav("Person ahead.", t=100.0)
        a.admit(e)
        assert a.should_speak(e, now=100.5)[0] is True
        speak, reason = a.should_speak(e, now=103.0)
        assert speak is False and "expired" in reason

    def test_a_hazard_gets_a_longer_window_than_a_description(self):
        assert SpeechEvent.EXPIRY_S[sa.CRITICAL] > SpeechEvent.EXPIRY_S[sa.NAVIGATION]

    def test_age_is_measured_from_the_decision_not_the_queue(self):
        """Measuring from queue insertion would hide the queue wait — the very thing that makes an
        utterance stale."""
        e = SpeechEvent("x", kind=sa.NAVIGATION, generated_ts=100.0, queued_ts=101.5)
        assert e.age(102.0) == pytest.approx(2.0)

    def test_an_event_with_no_provenance_is_never_silently_discarded(self):
        e = SpeechEvent("Stop.", kind=sa.CRITICAL)
        assert e.expired(now=99999.0) is False


class TestProvenance:
    def test_every_event_carries_its_source_frame(self):
        e = SpeechEvent("Car ahead.", kind=sa.CRITICAL, frame_id=4812, capture_ts=100.0)
        assert e.frame_id == 4812
        assert "frame=4812" in e.describe()

    def test_sequence_numbers_are_monotonic(self):
        a, b = nav("first"), nav("second")
        assert b.seq > a.seq

    def test_safety_relevance_is_explicit(self):
        assert crit("x").safety_relevant is True
        assert nav("x").safety_relevant is True
        assert interaction("x").safety_relevant is False


class TestTransitions:
    """§9's list: obstacle appears, moves, disappears, normal->critical, critical->clear."""

    @pytest.mark.parametrize("sequence", [
        ["Person ahead.", "Person on your left.", "Clear."],          # moves then goes
        ["Clear.", "Person ahead."],                                   # appears
        ["Person ahead.", "Clear."],                                   # disappears
    ])
    def test_only_the_final_state_is_spoken(self, sequence):
        a = Arbiter()
        queued = []
        for i, text in enumerate(sequence):
            e = nav(text, t=100.0 + i * 0.1)
            keep, _ = a.drop_for(e, queued)
            queued = keep + [e]
            a.admit(e)
        assert [q.text for q in queued] == [sequence[-1]]

    def test_normal_then_critical_speaks_the_critical(self):
        a = Arbiter()
        queued = []
        for text in ("Person ahead.", "Clear."):
            e = nav(text, 100.0)
            keep, _ = a.drop_for(e, queued)
            queued = keep + [e]
            a.admit(e)
        hazard = crit("Vehicle directly ahead.", 100.5)
        keep, drop = a.drop_for(hazard, queued)
        queued = keep + [hazard]
        a.admit(hazard)
        assert [q.text for q in queued] == ["Vehicle directly ahead."]
        assert a.should_speak(hazard, now=100.6)[0] is True

    def test_critical_then_clear_does_not_let_clear_cancel_the_hazard(self):
        """A hazard already queued must not be discarded by a subsequent routine 'clear'."""
        a = Arbiter()
        hazard = crit("Vehicle directly ahead.", 100.0)
        a.admit(hazard)
        clear = nav("Clear.", 100.2)
        keep, drop = a.drop_for(clear, [hazard])
        assert hazard in keep and drop == []
