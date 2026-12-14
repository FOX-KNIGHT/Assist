"""speech_arbiter.py — frame-freshness arbitration for spoken guidance (SAFETY-01).

The failure this exists to prevent
----------------------------------
Frame 100 sees a clear path and the system decides to say "Person ahead." Speech synthesis takes
one to three seconds. Frame 101 arrives and a vehicle is now in the path. If the queue simply
plays what it was given, the user hears about frame 100's world while frame 101's vehicle is the
thing about to hit them.

The rule
--------
    The latest valid frame always supersedes information from older frames.

Why supersession, not frame age
-------------------------------
The obvious implementation — "discard any utterance whose frame is older than the newest frame" —
discards everything. At 25 fps, an utterance that takes two seconds to speak is fifty frames stale
before it finishes, and that is unavoidable: speech is slow and the world is not. A rule phrased
that way silences the system completely, which is exactly the failure mode a previous pass here
already produced once by expiring utterances on age alone.

So the question asked is not "is this frame old?" but **"has something newer of the same kind
replaced it?"** Only one navigation observation can be pending at a time; a newer one makes the
older one meaningless, and the older one is DROPPED rather than requeued. That bounds the backlog
at one and keeps what is spoken tied to the most recent decision.

Priority, and what preempts what
--------------------------------
    CRITICAL          a hazard now — preempts everything, never itself dropped
    INTERACTION       the user asked; they are waiting for an answer
    NAVIGATION        routine description — only the newest survives
    INFORMATION       lowest, dropped freely

A critical hazard arriving while a routine description is queued does not wait behind it. The
routine one is discarded, not reordered: an observation that was superseded does not become
correct again by being later in the queue.

This module is pure decision logic — no queue, no audio, no clock of its own — so every branch is
testable without a TTS engine or a phone.
"""
from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass, field

# Utterance classes, most important first. Values are the arbitration order.
CRITICAL = 3
INTERACTION = 2
NAVIGATION = 1
INFORMATION = 0

KIND_NAMES = {CRITICAL: "critical", INTERACTION: "interaction",
              NAVIGATION: "navigation", INFORMATION: "information"}

# Urgency at or above which an utterance is treated as a hazard that may preempt.
CRITICAL_URGENCY = 4

_seq = itertools.count(1)


@dataclass
class SpeechEvent:
    """One thing the system intends to say, with the provenance needed to decide if it still
    should. `frame_id` and `capture_ts` are carried for diagnosis and reporting; the arbitration
    itself keys off `kind` and `seq`, for the reason in the module docstring."""

    text: str
    urgency: int = 1
    kind: int = NAVIGATION
    frame_id: int | None = None
    capture_ts: float | None = None      # when the camera took the frame
    generated_ts: float | None = None    # when the decision was made
    queued_ts: float | None = None       # when it entered the audio queue
    lang: str = "en"
    azimuth: float = 0.0
    seq: int = field(default_factory=lambda: next(_seq))

    # SAFETY-02: which perception cycle produced this, and WHAT it asserts about the world.
    #
    # `generation` alone is not enough and `state_token` alone is not enough — the pair is what
    # makes supersession safe. See Arbiter.superseded for the reasoning.
    generation: int = 0
    state_token: "str | None" = None

    # How long a queued utterance stays valid, per kind.
    #
    # These are validity windows, not delays: nothing waits this long on purpose. A navigation
    # observation describes a scene that has moved on within a couple of seconds of walking, so it
    # is worthless after that. A critical hazard is given a longer window because it is better to
    # hear "vehicle ahead" slightly late than not at all, and because nothing supersedes it.
    EXPIRY_S = {CRITICAL: 4.0, INTERACTION: 8.0, NAVIGATION: 2.0, INFORMATION: 1.5}

    def age(self, now: float) -> float:
        """Seconds since the decision was made — NOT since it was queued.

        Measuring from generation is the honest choice: the queue wait is part of the staleness
        the user experiences, so hiding it behind a queue timestamp would make an old observation
        look fresh at exactly the moment the check matters.
        """
        origin = self.generated_ts if self.generated_ts is not None else self.queued_ts
        return 0.0 if origin is None else max(0.0, now - origin)

    def expired(self, now: float) -> bool:
        if self.generated_ts is None and self.queued_ts is None:
            return False          # no provenance: cannot judge, so do not silently discard
        return self.age(now) > self.EXPIRY_S.get(self.kind, 2.0)

    @property
    def safety_relevant(self) -> bool:
        return self.kind in (CRITICAL, NAVIGATION)

    @property
    def preempts(self) -> bool:
        """Whether this may interrupt audio already playing."""
        return self.kind == CRITICAL or self.urgency >= CRITICAL_URGENCY

    def describe(self) -> str:
        f = "" if self.frame_id is None else f" frame={self.frame_id}"
        return f"<{KIND_NAMES.get(self.kind, self.kind)} u{self.urgency}{f} seq={self.seq}>"


class Arbiter:
    """Decides what may be queued, what must be dropped, and what may interrupt.

    Holds only the newest sequence number seen per kind. Deliberately not a queue: the caller owns
    the queue, and this owns the policy, so the policy can be tested exhaustively without one.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._newest_by_kind: dict[int, int] = {}
        self.dropped_superseded = 0
        self.dropped_expired = 0
        self.preemptions = 0

        # SAFETY-02: the newest perception cycle, and what it says the world currently is.
        self.current_generation = 0
        self.current_state_token: "str | None" = None
        self.spoken_current = 0

    def observe(self, generation: int, state_token: "str | None") -> None:
        """Record what the newest perception cycle concluded.

        Called once per assistance decision — NOT once per camera frame. The distinction is the
        whole safety of this mechanism: see `superseded`.
        """
        with self._lock:
            if generation >= self.current_generation:
                self.current_generation = generation
                self.current_state_token = state_token

    def admit(self, event: SpeechEvent) -> None:
        """Record an event as the newest of its kind. Call when it is queued."""
        with self._lock:
            prev = self._newest_by_kind.get(event.kind, 0)
            if event.seq > prev:
                self._newest_by_kind[event.kind] = event.seq

    def superseded(self, event: SpeechEvent) -> bool:
        """Is this utterance still what the newest perception says about the world?"""
        with self._lock:
            if event.generation <= 0 or self.current_generation <= 0:
                if event.kind == CRITICAL:
                    return False
                return self._newest_by_kind.get(event.kind, 0) > event.seq

            newer_exists = self.current_generation > event.generation
            world_changed = self.current_state_token != event.state_token
            return newer_exists and world_changed

    def should_speak(self, event: SpeechEvent, now: float) -> tuple[bool, str]:
        """`(speak, reason)` — the check made immediately BEFORE playback, not at queue time."""
        with self._lock:
            if self.superseded(event):
                self.dropped_superseded += 1
                return False, "superseded by a newer observation of the same kind"
            if event.expired(now):
                self.dropped_expired += 1
                return False, f"expired ({event.age(now):.2f}s old)"
            return True, "current"

    def drop_for(self, incoming: SpeechEvent, queued: list) -> tuple[list, list]:
        """Split `queued` into `(keep, drop)` given `incoming` is about to be enqueued."""
        with self._lock:
            keep, drop = [], []
            for item in queued:
                if not isinstance(item, SpeechEvent):
                    keep.append(item)
                    continue
                if incoming.kind == NAVIGATION and item.kind == NAVIGATION:
                    drop.append(item)
                elif incoming.preempts and item.kind not in (CRITICAL, INTERACTION):
                    drop.append(item)
                else:
                    keep.append(item)
            if drop and incoming.preempts:
                self.preemptions += 1
            self.dropped_superseded += len(drop)
            return keep, drop

    def stats(self) -> dict:
        with self._lock:
            return {
                "dropped_superseded": self.dropped_superseded,
                "dropped_expired": self.dropped_expired,
                "preemptions": self.preemptions,
            }
