"""VOICE-03: the assistant must not be deaf to the answers to its own questions.

The bug, exactly:

    SYSTEM: "Someone I don't recognise is nearby. Do you want to register them?"
    USER:   "Yes."
    MIC:    [MIC] Ignored (no wake word, and not inside a command window).

`_recognize_and_forward` dispatched an utterance only if `WakeGate.consider()` approved it, and
"yes" carries no wake phrase. Unless the reply happened to land inside the 12-second window left
open by an earlier "hey assistant", it was discarded and never reached `/api/voice_query` — so
`FaceRegistrationDialogue.handle_utterance` was never called and the dialogue timed out in
AWAITING_CONFIRM. The user answered; nothing was listening.

The rule now: **an utterance is addressed to the assistant if it carries the wake phrase OR if the
assistant just asked a question.**
"""
import pytest

import mic_listener as ml
import wake_word as ww


class _Recognizer:
    """Stands in for speech_recognition.Recognizer, returning a fixed transcript."""

    def __init__(self, text):
        self.text = text

    def recognize_google(self, audio, language=None):
        return self.text


@pytest.fixture
def dispatched(monkeypatch):
    """Capture what, if anything, reaches /api/voice_query."""
    sent = []

    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"response": "ok"}

    monkeypatch.setattr(ml.requests, "post",
                        lambda url, **kw: (sent.append((url, kw.get("json"))), _Resp())[1])
    # A fresh gate per test: the window is global state and leaks between tests otherwise.
    monkeypatch.setattr(ml, "_WAKE_GATE", ww.WakeGate())
    return sent


def _hear(text, monkeypatch, *, floor: bool):
    monkeypatch.setattr(ml, "_assistant_holds_floor", lambda: floor)
    ml._recognize_and_forward(_Recognizer(text), b"\x00\x00" * 8000, "en-US")


def _queries(sent):
    return [payload.get("query") for url, payload in sent if payload]


class TestTheReportedBug:
    def test_yes_is_dispatched_when_the_assistant_asked_a_question(self, dispatched, monkeypatch):
        _hear("yes", monkeypatch, floor=True)
        assert _queries(dispatched) == ["yes"], (
            "the answer to the assistant's own question must reach the orchestrator"
        )

    def test_yes_is_still_ignored_when_nothing_asked_anything(self, dispatched, monkeypatch):
        """The gate is not simply removed. Unprompted speech is still not a command."""
        _hear("yes", monkeypatch, floor=False)
        assert _queries(dispatched) == []

    def test_a_spoken_name_reaches_the_dialogue(self, dispatched, monkeypatch):
        _hear("Rahul", monkeypatch, floor=True)
        assert _queries(dispatched) == ["Rahul"]

    def test_no_is_dispatched_so_a_decline_is_actually_recorded(self, dispatched, monkeypatch):
        """A dropped "no" is worse than a dropped "yes": the dialogue times out instead of
        recording the decline, so it asks again on the next dwell."""
        _hear("no", monkeypatch, floor=True)
        assert _queries(dispatched) == ["no"]

    def test_the_whole_utterance_is_sent_not_a_stripped_remainder(self, dispatched, monkeypatch):
        """There is no wake phrase to strip — the entire sentence is the answer."""
        _hear("yes please register them", monkeypatch, floor=True)
        assert _queries(dispatched) == ["yes please register them"]


class TestTheWakePathIsUnchanged:
    def test_a_bare_wake_phrase_acknowledges_and_does_not_dispatch(self, dispatched, monkeypatch):
        acks = []
        monkeypatch.setattr(ml, "_speak_ack", lambda: acks.append(True))
        _hear("hey assistant", monkeypatch, floor=False)
        assert acks == [True]
        assert _queries(dispatched) == [], "a bare wake phrase is a request for attention"

    def test_a_wake_phrase_with_a_command_dispatches_the_command(self, dispatched, monkeypatch):
        _hear("hey assistant start navigation", monkeypatch, floor=False)
        assert _queries(dispatched) == ["start navigation"]

    def test_a_follow_up_inside_the_window_still_works(self, dispatched, monkeypatch):
        monkeypatch.setattr(ml, "_speak_ack", lambda: None)
        _hear("hey assistant", monkeypatch, floor=False)
        _hear("where am i", monkeypatch, floor=False)
        assert _queries(dispatched) == ["where am i"]

    def test_unrelated_speech_is_still_ignored(self, dispatched, monkeypatch):
        _hear("did you watch the match last night", monkeypatch, floor=False)
        assert _queries(dispatched) == []


class TestFailureIsSafe:
    def test_an_unreachable_orchestrator_falls_back_to_the_old_behaviour(self, monkeypatch):
        """`_assistant_holds_floor` must never raise into the listener loop."""
        def _boom(*a, **kw):
            raise ConnectionError("refused")
        monkeypatch.setattr(ml.requests, "get", _boom)
        assert ml._assistant_holds_floor() is False

    def test_a_non_200_is_treated_as_no_floor(self, monkeypatch):
        class _R:
            status_code = 503

            @staticmethod
            def json():
                return {}
        monkeypatch.setattr(ml.requests, "get", lambda *a, **kw: _R())
        assert ml._assistant_holds_floor() is False

    def test_a_floor_response_is_read(self, monkeypatch):
        class _R:
            status_code = 200

            @staticmethod
            def json():
                return {"holds_floor": True, "state": "face_registration_listening"}
        monkeypatch.setattr(ml.requests, "get", lambda *a, **kw: _R())
        assert ml._assistant_holds_floor() is True


class TestWakePhraseVariants:
    """PART 2: recognise what people and ASR actually produce, without opening it up to
    everything."""

    @pytest.mark.parametrize("heard", [
        "hey assistant",
        "hey, assistant",
        "hey assistance",          # the ASR mangling that made exact matching useless
        "um hey assistant",        # recognisers prepend filler
        "ok assistant",
    ])
    def test_accepted(self, heard):
        woken, _ = ww.find_wake(heard)
        assert woken is True

    @pytest.mark.parametrize("heard", [
        "the assistant said hello",   # merely mentioning it
        "assistant",                  # bare, deliberately not a wake phrase
        "a system error occurred",
    ])
    def test_rejected(self, heard):
        woken, _ = ww.find_wake(heard)
        assert woken is False, "false activation is what the similarity gate exists to prevent"
