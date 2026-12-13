"""Tests for the spoken face-registration dialogue (FACE-02).

A fake clock throughout: the feature is defined by durations (five seconds of dwell, a dialogue
timeout, a decline cooldown) and a test that actually waited them out would be slow and flaky
while proving no more.
"""
import pytest

import face_registration as fr
from face_registration import FaceRegistrationDialogue


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


@pytest.fixture
def clock():
    return _Clock()


@pytest.fixture
def dlg(clock):
    return FaceRegistrationDialogue(clock=clock)


def _see(dlg, clock, seconds, *, step=0.5, face=True, state="unknown"):
    """Hold a face in view for `seconds`, returning the first prompt produced."""
    out = None
    elapsed = 0.0
    while elapsed < seconds:
        r = dlg.note_face(face_detected=face, state=state, frame_jpeg=b"jpeg")
        out = out or r
        clock.advance(step)
        elapsed += step
    return out


class TestDwell:
    def test_no_offer_before_five_seconds(self, dlg, clock):
        assert _see(dlg, clock, 4.0) is None

    def test_offer_after_five_seconds(self, dlg, clock):
        assert _see(dlg, clock, 6.0) == fr.PROMPT_OFFER

    def test_an_empty_room_never_triggers_an_offer(self, dlg, clock):
        """The whole reason the service reports `face_detected` separately: 'nobody there' and
        'somebody I don't know' both arrive as state='unknown'."""
        assert _see(dlg, clock, 30.0, face=False) is None

    def test_a_known_person_is_never_offered_for_registration(self, dlg, clock):
        assert _see(dlg, clock, 30.0, state="known") is None

    def test_a_brief_detection_gap_does_not_restart_the_count(self, dlg, clock):
        """Detectors drop a face for a frame constantly. Restarting on every gap would mean the
        threshold is never reached on real footage."""
        _see(dlg, clock, 3.0)
        dlg.note_face(face_detected=False, state="unknown")  # one dropped frame
        clock.advance(0.5)
        assert _see(dlg, clock, 3.0) == fr.PROMPT_OFFER

    def test_leaving_and_returning_does_restart_the_count(self, dlg, clock):
        _see(dlg, clock, 4.0)
        for _ in range(6):  # gone for longer than the grace period
            dlg.note_face(face_detected=False, state="unknown")
            clock.advance(0.5)
        assert _see(dlg, clock, 4.0) is None

    def test_the_offer_is_made_only_once_while_the_face_stays(self, dlg, clock):
        assert _see(dlg, clock, 6.0) == fr.PROMPT_OFFER
        # Still in view, dialogue open — it must not ask again every frame.
        assert _see(dlg, clock, 10.0) is None


class TestConfirmation:
    def test_yes_then_name_enrols(self, dlg, clock):
        _see(dlg, clock, 6.0)
        consumed, reply, name = dlg.handle_utterance("yes")
        assert (consumed, name) == (True, None)
        assert reply == fr.PROMPT_NAME
        consumed, reply, name = dlg.handle_utterance("Priya")
        assert consumed and name == "Priya"

    def test_yes_with_the_name_in_one_breath(self, dlg, clock):
        _see(dlg, clock, 6.0)
        consumed, reply, name = dlg.handle_utterance("yes this is Priya")
        assert consumed and name == "Priya", "asking again for a name just given feels deaf"

    def test_no_cancels_and_is_remembered(self, dlg, clock):
        _see(dlg, clock, 6.0)
        consumed, reply, name = dlg.handle_utterance("no")
        assert consumed and name is None and reply == fr.REPLY_CANCELLED
        # Same face still present: it must not ask again immediately.
        assert _see(dlg, clock, 10.0) is None

    def test_the_decline_cooldown_eventually_expires(self, dlg, clock):
        _see(dlg, clock, 6.0)
        dlg.handle_utterance("no")
        clock.advance(fr.DECLINE_COOLDOWN_S + 1)
        assert _see(dlg, clock, 6.0) == fr.PROMPT_OFFER

    def test_an_ambiguous_answer_asks_again_rather_than_enrolling(self, dlg, clock):
        _see(dlg, clock, 6.0)
        consumed, reply, name = dlg.handle_utterance("the weather is nice")
        assert consumed and name is None and reply == fr.PROMPT_OFFER

    def test_an_unusable_name_asks_again_rather_than_enrolling_nonsense(self, dlg, clock):
        _see(dlg, clock, 6.0)
        dlg.handle_utterance("yes")
        consumed, reply, name = dlg.handle_utterance(
            "um I am not really sure who this person is actually")
        assert consumed and name is None and reply == fr.REPLY_NOT_UNDERSTOOD

    def test_cancel_during_the_name_question(self, dlg, clock):
        _see(dlg, clock, 6.0)
        dlg.handle_utterance("yes")
        consumed, reply, name = dlg.handle_utterance("cancel")
        assert consumed and name is None and reply == fr.REPLY_CANCELLED


class TestFloorControl:
    def test_unrelated_speech_is_not_consumed_when_no_dialogue_is_open(self, dlg):
        assert dlg.handle_utterance("take me to the kitchen") == (False, "", None)

    def test_the_offer_lapses_and_releases_the_floor(self, dlg, clock):
        """A question asked into an empty room must not leave the system treating the user's next
        unrelated sentence as a person's name."""
        _see(dlg, clock, 6.0)
        clock.advance(fr.DIALOGUE_TIMEOUT_S + 1)
        assert dlg.awaiting_answer is False
        assert dlg.handle_utterance("Priya") == (False, "", None)

    def test_the_frame_offered_is_the_frame_enrolled(self, dlg, clock):
        _see(dlg, clock, 6.0)
        assert dlg.pending_frame_jpeg == b"jpeg"
        dlg.handle_utterance("yes")
        # Still held while the user is being asked for the name.
        assert dlg.pending_frame_jpeg == b"jpeg"


class TestNameExtraction:
    @pytest.mark.parametrize("said,expected", [
        ("Priya", "Priya"),
        ("his name is Arjun", "Arjun"),
        ("her name is Meera Rao", "Meera Rao"),
        ("this is Sam", "Sam"),
        ("it's Ravi", "Ravi"),
        ("yes, Priya", "Priya"),
        ("call them Dad", "Dad"),
    ])
    def test_names_people_actually_say(self, said, expected):
        assert fr.extract_name(said) == expected

    @pytest.mark.parametrize("said", [
        "yes", "no", "okay", "register", "",
        "I do not know who that is at all really",
    ])
    def test_things_that_are_not_names(self, said):
        assert fr.extract_name(said) is None, (
            "enrolling the wrong string is worse than asking again — it is spoken aloud on every "
            "future encounter and a blind user cannot inspect the gallery to fix it"
        )
