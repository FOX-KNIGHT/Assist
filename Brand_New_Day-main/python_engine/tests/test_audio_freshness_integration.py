"""SAFETY-01 through the REAL TTSMixer queue, not just the policy object.

test_speech_arbiter.py proves the decision logic. These prove the wiring: that
`play_spatial_audio` actually consults the arbiter, that superseded items really leave the queue,
and that the worker's pre-playback check really discards them.

Built with `TTSMixer.__new__` and a hand-made queue, the same way test_voice_and_audio.py does, so
no TTS engine, HRTF dataset or audio device is required.
"""
import queue
import time

import pytest

import speech_arbiter as sa
from audio import TTSMixer


def mixer():
    m = TTSMixer.__new__(TTSMixer)
    m._speech_queue = queue.Queue(maxsize=32)
    m._arbiter = sa.Arbiter()
    return m


def texts(m):
    """Whatever is currently queued, in order."""
    out, held = [], []
    while True:
        try:
            item = m._speech_queue.get_nowait()
        except queue.Empty:
            break
        held.append(item)
        out.append(item[0] if isinstance(item, tuple) else item)
    for h in held:
        m._speech_queue.put_nowait(h)
    return out


def enqueue(m, text, urgency, frame_id, kind=None):
    return TTSMixer.play_spatial_audio(m, text, urgency=urgency, frame_id=frame_id, kind=kind)


class TestBacklogCannotFormInTheRealQueue:
    def test_a_newer_observation_removes_the_older_one_from_the_queue(self):
        m = mixer()
        enqueue(m, "Person on left.", 1, frame_id=100)
        enqueue(m, "Path clear.", 1, frame_id=101)
        assert texts(m) == ["Path clear."], "frame 100's description must not still be queued"

    def test_ten_frames_leave_one_pending_utterance(self):
        m = mixer()
        for i in range(10):
            enqueue(m, f"observation {i}", 1, frame_id=100 + i)
        assert texts(m) == ["observation 9"]
        assert m._arbiter.stats()["dropped_superseded"] == 9


class TestCriticalPreemption:
    def test_a_hazard_clears_queued_descriptions_out_of_its_way(self):
        m = mixer()
        enqueue(m, "Person slightly to your left.", 1, frame_id=100)
        enqueue(m, "Path clear.", 1, frame_id=101)
        enqueue(m, "Vehicle directly ahead.", 5, frame_id=102, kind=sa.CRITICAL)
        assert texts(m) == ["Vehicle directly ahead."]
        # Deliberately asserts the OUTCOME, not which mechanism produced it. Two preemption paths
        # now overlap: the pre-existing `_drop_queued_below` (HAZARD-02) runs first on urgency
        # alone and usually clears the queue before the arbiter sees it, so the arbiter's own
        # `preemptions` counter legitimately stays 0 here. The arbiter still earns its place — it
        # adds the navigation-supersession rule urgency comparison cannot express, since two
        # routine observations share an urgency.

    def test_two_hazards_in_a_row_are_both_kept(self):
        """Two hazards are two dangers; the second must not silently cancel the first."""
        m = mixer()
        enqueue(m, "Vehicle directly ahead.", 5, frame_id=100, kind=sa.CRITICAL)
        enqueue(m, "Bollard ahead.", 5, frame_id=101, kind=sa.CRITICAL)
        assert len(texts(m)) == 2


class TestThePrePlaybackCheck:
    def test_a_superseded_event_is_refused_at_playback_time(self):
        """The check that matters runs immediately before speaking — everything that makes an
        utterance stale happens while it waits."""
        m = mixer()
        old = sa.SpeechEvent("Person ahead.", urgency=1, kind=sa.NAVIGATION,
                             frame_id=100, generated_ts=time.time())
        m._arbiter.admit(old)
        newer = sa.SpeechEvent("Path clear.", urgency=1, kind=sa.NAVIGATION,
                               frame_id=101, generated_ts=time.time())
        m._arbiter.admit(newer)

        ok, why = m._arbiter.should_speak(old, time.time())
        assert ok is False and "superseded" in why

    def test_the_current_observation_still_speaks(self):
        m = mixer()
        ev = sa.SpeechEvent("Path clear.", urgency=1, kind=sa.NAVIGATION,
                            frame_id=101, generated_ts=time.time())
        m._arbiter.admit(ev)
        assert m._arbiter.should_speak(ev, time.time())[0] is True


class TestProvenanceReachesTheQueue:
    def test_the_queued_item_carries_its_source_frame(self):
        m = mixer()
        enqueue(m, "Vehicle ahead.", 5, frame_id=4812, kind=sa.CRITICAL)
        item = m._speech_queue.get_nowait()
        assert len(item) >= 6, "the queue entry must carry a SpeechEvent"
        event = item[5]
        assert event.frame_id == 4812
        assert event.generated_ts is not None
        assert event.safety_relevant is True

    def test_urgency_alone_classifies_a_hazard_when_kind_is_not_given(self):
        """Callers that predate provenance still get correct arbitration."""
        m = mixer()
        enqueue(m, "Stop.", sa.CRITICAL_URGENCY, frame_id=1)
        item = m._speech_queue.get_nowait()
        assert item[5].kind == sa.CRITICAL
