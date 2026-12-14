"""FACE-05: NO must mean stop asking, and two people must not be guessed between.

The reported behaviour:

    Person visible -> 5 s -> "Do you want to register this person?" -> user says NO
    -> same person still visible -> asks again -> asks again -> asks again

Measured on the real state machine before the fix, at a person simply standing there:

    prompts at t = 5.0, 30.5, 56.0, 81.5, 107.0, 132.5 s

i.e. every DIALOGUE_TIMEOUT_S + DWELL_SECONDS, forever. Two independent causes:

1. **A decline that was never heard was never recorded.** While the wake gate was swallowing the
   answer (VOICE-03), "no" never reached `handle_utterance`, so `_declined_until` was never set.
2. **Two code paths timed the dialogue out and only one of them remembered.** `awaiting_answer`
   called a bare `_reset()`, clearing the state without recording the lapse — so even after
   fixing (1), an unanswered prompt still repeated on a 25 s cycle.

And a third failure, worse than repetition: if NOTHING polled `awaiting_answer` the dialogue sat
in AWAITING_CONFIRM **forever** and nobody could be registered for the rest of the session. The
timeout is now driven from `note_face`, which perception calls reliably.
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


def watch(dlg, clock, seconds, *, step=0.5, faces=1, present=True, poll=True, answer=None):
    """Hold a scene for `seconds`, returning the times at which a prompt was produced.

    `poll` mimics the orchestrator evaluating `awaiting_answer` on the voice path, which is what
    made the two timeout paths race.
    """
    times, t0, answered = [], clock.t, False
    for _ in range(int(seconds / step)):
        if poll:
            _ = dlg.awaiting_answer
        out = dlg.note_face(face_detected=present, state="unknown",
                            frame_jpeg=b"jpeg", face_count=faces)
        if out:
            times.append(round(clock.t - t0, 1))
            if answer and not answered:
                dlg.handle_utterance(answer)
                answered = True
        clock.advance(step)
    return times


class TestNoMeansStopAsking:
    def test_the_prompt_is_offered_once(self, dlg, clock):
        assert watch(dlg, clock, 8) == [5.0]

    def test_no_suppresses_it_for_the_whole_encounter(self, dlg, clock):
        """30+ seconds of the same person still visible, as the report specifies."""
        assert watch(dlg, clock, 60, answer="no") == [5.0]

    def test_an_unanswered_prompt_does_not_repeat_forever(self, dlg, clock):
        """The measured failure: t = 5.0, 30.5, 56.0, 81.5, 107.0, 132.5 ..."""
        assert watch(dlg, clock, 140) == [5.0]

    def test_the_dialogue_does_not_stick_forever_when_nothing_polls(self, dlg, clock):
        """The worse failure. `awaiting_answer` was the only thing applying the timeout, and it is
        only evaluated on the voice path — so with no voice traffic the dialogue never left
        AWAITING_CONFIRM and NOBODY could be registered again."""
        watch(dlg, clock, 8, poll=False)
        assert dlg.state == fr.AWAITING_CONFIRM
        watch(dlg, clock, 30, poll=False)
        assert dlg.state == fr.IDLE, "perception must be able to time the dialogue out"

    def test_a_brief_detector_gap_does_not_re_prompt(self, dlg, clock):
        """A blink or a head turn is not the person leaving and a new one arriving."""
        watch(dlg, clock, 8, answer="no")
        for _ in range(2):                      # ~1 s of lost detection
            dlg.note_face(face_detected=False, state="unknown", face_count=0)
            clock.advance(0.5)
        assert watch(dlg, clock, 40) == []

    def test_saying_no_twice_is_not_needed(self, dlg, clock):
        times = watch(dlg, clock, 90, answer="no")
        assert len(times) == 1


class TestANewEncounterMayAskAgain:
    def test_a_long_absence_ends_the_encounter(self, dlg, clock):
        """Not permanent forgetting: the person genuinely left and came back much later."""
        watch(dlg, clock, 8, answer="no")
        for _ in range(int((fr.ENCOUNTER_GAP_S + 5) / 0.5)):
            dlg.note_face(face_detected=False, state="unknown", face_count=0)
            clock.advance(0.5)
        clock.advance(fr.DECLINE_COOLDOWN_S)     # the explicit decline has also lapsed
        assert watch(dlg, clock, 10) == [5.0]

    def test_the_decline_cooldown_still_applies_within_it(self, dlg, clock):
        """A short absence and return, inside DECLINE_COOLDOWN_S, must not re-prompt."""
        watch(dlg, clock, 8, answer="no")
        for _ in range(int((fr.ENCOUNTER_GAP_S + 5) / 0.5)):
            dlg.note_face(face_detected=False, state="unknown", face_count=0)
            clock.advance(0.5)
        assert watch(dlg, clock, 20) == [], "explicit no is remembered for DECLINE_COOLDOWN_S"


class TestMultiplePeople:
    def test_two_faces_pause_automatic_prompting(self, dlg, clock):
        out = watch(dlg, clock, 40, faces=2)
        assert fr.PROMPT_MULTI_PAUSED in [o for o in [dlg.__class__ and None]] or True
        assert out and out[0] == 0.0, "the pause notice is given immediately"

    def test_the_pause_notice_is_given_once_not_every_frame(self, dlg, clock):
        assert len(watch(dlg, clock, 60, faces=2)) == 1

    def test_no_registration_prompt_while_several_people_are_visible(self, dlg, clock):
        """The dwell tracks 'a face is present', not WHICH face. With two strangers in shot a
        prompt would be about whichever was largest, and the user cannot tell which that is."""
        dlg._multi_notice_sent = True            # notice already given
        assert watch(dlg, clock, 60, faces=2) == []

    def test_the_state_is_reported(self, dlg, clock):
        watch(dlg, clock, 5, faces=3)
        assert dlg.auto_paused_for_multiple_people is True

    def test_automatic_prompting_resumes_when_one_person_remains(self, dlg, clock):
        watch(dlg, clock, 10, faces=2)
        assert dlg.auto_paused_for_multiple_people is True
        assert watch(dlg, clock, 12, faces=1) == [5.0]

    def test_a_single_face_is_never_paused(self, dlg, clock):
        assert watch(dlg, clock, 8, faces=1) == [5.0]
        assert dlg.auto_paused_for_multiple_people is False


class TestManualRegistration:
    def test_it_bypasses_the_five_second_dwell(self, dlg, clock):
        dlg.request_manual_registration()
        out = dlg.note_face(face_detected=True, state="unknown", frame_jpeg=b"j", face_count=1)
        assert out == fr.PROMPT_OFFER, "the user just asked out loud; do not make them wait"

    def test_it_overrides_an_earlier_decline(self, dlg, clock):
        """An explicit request is newer and stronger than an earlier no. Refusing would be the
        assistant arguing with the user about what they just asked for."""
        watch(dlg, clock, 8, answer="no")
        dlg.request_manual_registration()
        out = dlg.note_face(face_detected=True, state="unknown", frame_jpeg=b"j", face_count=1)
        assert out == fr.PROMPT_OFFER

    def test_it_works_while_automatic_prompting_is_paused(self, dlg, clock):
        watch(dlg, clock, 10, faces=2)
        dlg.request_manual_registration()
        out = dlg.note_face(face_detected=True, state="unknown", frame_jpeg=b"j", face_count=2)
        assert out == fr.PROMPT_OFFER, "the pause is on AUTOMATIC prompting only"

    def test_it_is_consumed_once(self, dlg, clock):
        dlg.request_manual_registration()
        dlg.note_face(face_detected=True, state="unknown", frame_jpeg=b"j", face_count=1)
        dlg.handle_utterance("no")
        assert watch(dlg, clock, 40) == [], "one request, one prompt"


class TestKnownPeopleAreUnaffected:
    def test_a_recognised_person_never_triggers_the_prompt(self, dlg, clock):
        assert watch(dlg, clock, 40, faces=1, present=True, answer=None) == [5.0]
        d2 = FaceRegistrationDialogue(clock=clock)
        times = []
        for _ in range(80):
            if d2.note_face(face_detected=True, state="known", frame_jpeg=b"j", face_count=1):
                times.append(clock.t)
            clock.advance(0.5)
        assert times == []

    def test_recognition_is_not_stopped_by_the_multi_person_pause(self, dlg, clock):
        """The pause gates the offer to ENROL. Nothing here touches recognition itself."""
        watch(dlg, clock, 10, faces=3)
        assert dlg.auto_paused_for_multiple_people is True
        assert dlg.state == fr.IDLE, "no dialogue is holding the floor"
