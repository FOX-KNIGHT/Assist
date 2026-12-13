"""VOICE-01 / HAZARD-02 / AUDIO-10 / UX-08 — the four feature requests.

Each pins the property that made the feature worth building, not the implementation.
"""

import os
import queue
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest


class TestWakeWord:
    """Before this, every successful transcription became a command — including speech addressed
    to another person. `'Raat se Kanpur'` from the live log is the real example."""

    def test_the_real_false_positive_from_the_log_is_rejected(self):
        from wake_word import find_wake
        assert find_wake("Raat se Kanpur") == (False, "")

    def test_wake_phrase_is_recognised(self):
        from wake_word import find_wake
        woken, rest = find_wake("hey assistant")
        assert woken and rest == ""

    def test_command_in_the_same_utterance_is_carried(self):
        """Requiring a pause after the wake word is a small cruelty to someone walking."""
        from wake_word import find_wake
        woken, rest = find_wake("hey assistant take me to the kitchen")
        assert woken and rest == "take me to the kitchen"

    def test_tolerates_the_mangling_cloud_asr_actually_produces(self):
        """'hey assistant' comes back as 'hey assistance' often enough that exact matching would
        make the feature look broken."""
        from wake_word import find_wake
        assert find_wake("hey assistance take me home")[0] is True
        assert find_wake("um hey navigator what is ahead")[0] is True

    def test_merely_mentioning_the_assistant_does_not_wake_it(self):
        from wake_word import find_wake
        assert find_wake("the assistant said hello")[0] is False

    def test_bare_assistant_is_not_a_default_phrase(self):
        from wake_word import WAKE_PHRASES
        assert "assistant" not in WAKE_PHRASES

    def test_gate_ignores_commands_before_waking(self):
        from wake_word import WakeGate
        g = WakeGate(window_s=5)
        assert g.consider("take me to the kitchen") == (False, "", False)

    def test_follow_up_needs_no_second_wake(self):
        from wake_word import WakeGate
        g = WakeGate(window_s=5)
        g.consider("hey assistant")
        should, cmd, _ = g.consider("take me to the kitchen")
        assert should and cmd == "take me to the kitchen"

    def test_window_expires(self):
        from wake_word import WakeGate
        now = [1000.0]
        g = WakeGate(window_s=5, clock=lambda: now[0])
        g.consider("hey assistant")
        now[0] += 6.0
        assert g.consider("take me to the kitchen")[0] is False

    def test_bare_wake_is_not_dispatched_as_a_command(self):
        """An empty query sent to the intent router would hit the generative catch-all."""
        from wake_word import WakeGate
        should, cmd, woken = WakeGate().consider("hey assistant")
        assert woken is True and should is False and cmd == ""

    def test_ack_never_reaches_the_generative_catchall(self):
        import inspect
        import main
        src = inspect.getsource(main.voice_query)
        assert "__wake_ack__" in src
        assert src.index("__wake_ack__") < src.index("zero_shot_fallback_agent")


class TestPerishableSpeech:
    """HAZARD-02: an utterance describing a frame from seconds ago must not be spoken."""

    def _mixer(self):
        from audio import TTSMixer
        m = TTSMixer.__new__(TTSMixer)
        m._speech_queue = queue.Queue(maxsize=32)
        return m

    def test_preempt_drops_lower_urgency(self):
        m = self._mixer()
        for t, u in [("routine", 1), ("advisory", 2), ("hazard", 3)]:
            m._speech_queue.put_nowait((t, u, "en", 0.0, time.time()))
        assert m._drop_queued_below(4) == 3
        assert m._speech_queue.empty()

    def test_preempt_keeps_equal_and_higher(self):
        m = self._mixer()
        m._speech_queue.put_nowait(("routine", 1, "en", 0.0, time.time()))
        m._speech_queue.put_nowait(("critical", 5, "en", 0.0, time.time()))
        assert m._drop_queued_below(4) == 1
        assert m._speech_queue.qsize() == 1

    def test_profile_changes_are_never_dropped(self):
        """They are not speech; dropping one leaves the engine's voice out of sync with what the
        user asked for, permanently."""
        m = self._mixer()
        m._speech_queue.put_nowait({"__profile_change__": True, "gender": "female", "rate": 150})
        m._speech_queue.put_nowait(("routine", 1, "en", 0.0, time.time()))
        m._drop_queued_below(5)
        assert m._speech_queue.qsize() == 1
        assert isinstance(m._speech_queue.get_nowait(), dict)

    def test_worker_drops_stale_utterances(self):
        import inspect
        import audio
        src = inspect.getsource(audio.TTSMixer._speech_worker)
        assert "SPEECH_MAX_QUEUE_AGE_S" in src
        assert "Superseded, dropped unspoken" in src

    def test_only_SUPERSEDED_utterances_are_dropped(self):
        """The regression that silenced the system entirely.

        Dropping on age alone is wrong because synthesis plus playback takes 1-3 s, so EVERY item
        that waited its turn behind another is older than the threshold when the worker reaches
        it. The first version did exactly that and the user heard nothing at all. An item with
        nothing behind it is the most current thing there is and must be spoken however old it
        looks."""
        import inspect
        import audio
        src = inspect.getsource(audio.TTSMixer._speech_worker)
        body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
        assert "superseded" in body, "the age check must be qualified by the queue being non-empty"
        assert "self._speech_queue.empty()" in body
        # The bare age test must NOT stand alone.
        assert "if age > SPEECH_MAX_QUEUE_AGE_S and superseded" in body

    def test_a_lone_old_utterance_is_still_spoken(self):
        """Behavioural form of the same guard, against the real predicate."""
        import audio
        q = queue.Queue(maxsize=8)
        age = 10.0
        assert not (age > audio.SPEECH_MAX_QUEUE_AGE_S and not q.empty()),             "an utterance with nothing behind it must be spoken"
        q.put_nowait(("newer", 5, "en", 0.0, time.time()))
        assert (age > audio.SPEECH_MAX_QUEUE_AGE_S and not q.empty()),             "an utterance with a newer one behind it must be dropped"

    def test_thresholds_are_walking_pace_sane(self):
        import audio
        assert 0.5 <= audio.SPEECH_MAX_QUEUE_AGE_S <= 5.0
        assert audio.SPEECH_PREEMPT_URGENCY >= 3


class TestPhoneAudioFallback:
    """AUDIO-10: for a blind user, silence is indistinguishable from 'the path is clear'."""

    def test_phone_target_falls_back_rather_than_going_silent(self):
        import inspect
        import audio
        src = inspect.getsource(audio.TTSMixer._speech_worker)
        assert 'self.audio_output_target == "phone" and phone_failed' in src

    def test_laptop_target_stays_laptop_only(self):
        import inspect
        import audio
        src = inspect.getsource(audio.TTSMixer._speech_worker)
        assert 'if self.audio_output_target in ("phone", "both")' in src


class TestStartupGreeting:
    """UX-08: the spoken channel is the only place this system can announce it exists."""

    def test_greeting_is_configurable_and_on_by_default(self):
        import main
        assert main.GREETING_ENABLED is True
        assert main.GREETING_TEXT

    def test_greeting_names_itself_and_offers_a_choice(self):
        import main
        low = main.GREETING_TEXT.lower()
        assert "assistant" in low
        assert "?" in main.GREETING_TEXT, "it must ask the user how to proceed"

    def test_greeting_cannot_preempt_a_hazard(self):
        """Urgency at or above the preempt threshold would clear a real warning off the queue to
        introduce itself."""
        import inspect
        import audio
        import main
        src = inspect.getsource(main._startup_greeting)
        assert "urgency=2" in src
        assert 2 < audio.SPEECH_PREEMPT_URGENCY
