"""assistant_state.py — the assistant's conversational state, in one place (VOICE-03).

Why this module exists
----------------------
Before it, "is the assistant currently talking to the user?" was answered by reading several
unrelated flags in different processes: `WakeGate._awake_until` in `mic_listener`,
`FaceRegistrationDialogue.state` in the orchestrator, and nothing at all for startup. Nobody owned
the question, so nobody could answer it — and one consequence was severe enough to be worth
stating at the top of the file:

    The assistant asked "Do you want to register them?" and was then STRUCTURALLY DEAF to the
    answer.

`mic_listener._recognize_and_forward` dispatches an utterance only if `WakeGate.consider()` says
so, and "yes" carries no wake phrase. Unless the reply happened to land inside the 12-second
window left open by an earlier "hey assistant", it was dropped with `Ignored (no wake word)` and
never reached the orchestrator at all. The dialogue then sat in AWAITING_CONFIRM until it timed
out. The user answered; nothing was listening.

The rule this module encodes
----------------------------
**An utterance is addressed to the assistant if it carries the wake phrase OR if the assistant
just asked the user a question.** The second half had no representation anywhere, which is why it
could not be honoured.

What this module is NOT
-----------------------
It does not replace `FaceRegistrationDialogue` (which owns the registration conversation and its
own 30 tests) or `WakeGate` (which owns wake-phrase matching). It coordinates them, and it answers
the two questions each of them needs from the other:

    holds_floor              -> mic_listener: dispatch this utterance even with no wake word
    suppress_routine_speech  -> main.py: do not narrate over an active conversation

Pure state and strings. No I/O, no threads, no network — so every transition below is testable
without a microphone, a camera or a running orchestrator.
"""

from __future__ import annotations

import time as _time

# ---------------------------------------------------------------------------
# States
# ---------------------------------------------------------------------------

STARTING = "starting"
INTRO = "intro"
STARTUP_LISTENING = "startup_listening"
NAVIGATION_ACTIVE = "navigation_active"
WAKE_LISTENING = "wake_listening"
COMMAND_LISTENING = "command_listening"
SETTINGS_MENU = "settings_menu"
FACE_REGISTRATION_PROMPT = "face_registration_prompt"
FACE_REGISTRATION_LISTENING = "face_registration_listening"
FACE_NAME_LISTENING = "face_name_listening"
TEMPORARILY_PAUSED = "temporarily_paused"
SAFETY_OVERRIDE = "safety_override"

# States in which the assistant has asked something and is waiting for the user. In every one of
# these, an utterance with no wake phrase is still meant for us.
_FLOOR_STATES = frozenset({
    STARTUP_LISTENING,
    COMMAND_LISTENING,
    SETTINGS_MENU,
    FACE_REGISTRATION_LISTENING,
    FACE_NAME_LISTENING,
})

# States during which routine navigation narration is held back so it does not talk over a
# conversation the user is part of. Hazards are never held — see `may_speak`.
_QUIET_STATES = _FLOOR_STATES | {INTRO, FACE_REGISTRATION_PROMPT, TEMPORARILY_PAUSED}


# ---------------------------------------------------------------------------
# Speech categories (PART 7)
# ---------------------------------------------------------------------------
#
# These are the USER-FACING categories. They map onto `speech_arbiter`'s four arbitration kinds
# rather than replacing them: the arbiter's kinds are about supersession and lifetime, these are
# about what the utterance is FOR. Two names for two different questions, deliberately not merged.

SAFETY_CRITICAL = "safety_critical"     # "Stop. Vehicle ahead."
SAFETY_WARNING = "safety_warning"       # "Move slightly right to avoid a chair."
CONVERSATION = "conversation"           # "What name should I use?"
NAVIGATION = "navigation"               # routine guidance
SYSTEM = "system"                       # "Navigation started."
DIAGNOSTIC = "diagnostic"               # never spoken; logs and telemetry only

# Ordering used only for reporting and tests. The RUNTIME priority decision is made by
# `speech_arbiter`, because a static integer ladder cannot express "a hazard clears the queue but
# must not discard a question the user is mid-way through answering".
CATEGORY_ORDER = (SAFETY_CRITICAL, SAFETY_WARNING, CONVERSATION, NAVIGATION, SYSTEM, DIAGNOSTIC)


def arbiter_kind(category: str) -> int:
    """Map a user-facing category onto the arbiter's arbitration kind.

    Imported lazily so this module stays importable in a bare unit test with no audio stack.
    """
    import speech_arbiter as sa
    return {
        SAFETY_CRITICAL: sa.CRITICAL,
        SAFETY_WARNING: sa.NAVIGATION,
        CONVERSATION: sa.INTERACTION,
        NAVIGATION: sa.NAVIGATION,
        SYSTEM: sa.INFORMATION,
        DIAGNOSTIC: sa.INFORMATION,
    }.get(category, sa.NAVIGATION)


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

INTRO_TEXT = ("Hello. I am your navigation assistant. Say start navigation to begin, "
              "change settings to adjust my voice, or what can you do to hear the commands.")
ACK_TEXT = "Yes, I'm listening."
NAV_STARTED_TEXT = "Navigation started."
NAV_ALREADY_TEXT = "Navigation is already running."
HELP_TEXT = ("You can say start navigation, stop navigation, change settings, "
             "speak slower, speak faster, be brief, or ask where am I.")
SETTINGS_OPEN_TEXT = "Which setting? You can say speech speed, voice, or volume."
SETTINGS_SPEED_TEXT = "Choose slow, normal, or fast."
NOT_UNDERSTOOD_TEXT = "Sorry, I didn't catch that."

# How long the assistant holds the floor waiting for an answer before giving up and returning to
# whatever it was doing. A question asked into an empty room must not leave the system treating
# the user's next unrelated sentence as an answer.
FLOOR_TIMEOUT_S = 20.0

# The startup menu waits longer: the user may still be putting the phone on.
STARTUP_TIMEOUT_S = 120.0


class AssistantStateMachine:
    """Explicit states and transitions. No scattered booleans.

    `clock` is injectable so every timeout below is testable without waiting for it.
    """

    def __init__(self, clock=None, *, auto_navigate: bool = False):
        self._clock = clock or _time.monotonic
        self._state = STARTING
        self._asked_at = 0.0
        self._floor_timeout = FLOOR_TIMEOUT_S
        # What to return to once a safety override or a conversation finishes. A single slot, not
        # a stack: nesting conversations is not a thing this assistant does, and a stack would
        # silently accumulate on a path that never pops.
        self._resume_to = NAVIGATION_ACTIVE
        # PART 4: navigation does NOT start by itself. Kept as a constructor flag rather than a
        # constant so the old behaviour is one argument away for anyone who needs it back.
        self._auto_navigate = auto_navigate
        self.navigation_running = False
        # Instrumentation.
        self.transitions: list[tuple[float, str, str, str]] = []

    # -- inspection ----------------------------------------------------------------------

    @property
    def state(self) -> str:
        """The current state, after applying any timeout that has silently expired.

        A property rather than a field because a floor timeout must take effect the moment it is
        READ, not only when something happens to call `tick()`. Otherwise a dialogue that nobody
        polls stays "waiting for an answer" forever, and the mic keeps routing unrelated speech
        into it.
        """
        self._expire_floor()
        return self._state

    @property
    def holds_floor(self) -> bool:
        """The assistant has asked something and is waiting for the user.

        THIS is what `mic_listener` needs: while it is true, an utterance with no wake phrase is
        still addressed to the assistant and must be dispatched rather than discarded.
        """
        return self.state in _FLOOR_STATES

    @property
    def suppress_routine_speech(self) -> bool:
        """Routine narration is held so it does not talk over a conversation.

        Only routine. `may_speak` is what actually enforces this, and it never holds a hazard.
        """
        return self.state in _QUIET_STATES

    def may_speak(self, category: str) -> bool:
        """Whether an utterance of this category may be produced in the current state.

        The one rule that must never be got wrong: **safety always wins.** A conversation is worth
        protecting from routine chatter, never from a hazard.
        """
        if category in (SAFETY_CRITICAL, SAFETY_WARNING, CONVERSATION, SYSTEM):
            return True
        if category == DIAGNOSTIC:
            return False
        return not self.suppress_routine_speech

    def seconds_waiting(self) -> float:
        return self._clock() - self._asked_at if self._asked_at else 0.0

    # -- transitions ---------------------------------------------------------------------

    def _to(self, new_state: str, reason: str) -> str:
        old, self._state = self._state, new_state
        self.transitions.append((self._clock(), old, new_state, reason))
        return new_state

    def _open_floor(self, new_state: str, reason: str, timeout: float | None = None) -> str:
        self._asked_at = self._clock()
        self._floor_timeout = timeout if timeout is not None else FLOOR_TIMEOUT_S
        return self._to(new_state, reason)

    def _expire_floor(self) -> None:
        if self._state not in _FLOOR_STATES or not self._asked_at:
            return
        if (self._clock() - self._asked_at) <= self._floor_timeout:
            return
        self._asked_at = 0.0
        # A lapsed conversation returns to navigation only if navigation was actually started.
        # Timing out of the STARTUP menu must NOT silently begin navigating: the user never asked
        # for it, and starting to narrate hazards at someone who has not engaged is exactly the
        # behaviour PART 4 exists to remove.
        target = NAVIGATION_ACTIVE if self.navigation_running else STARTUP_LISTENING
        self._to(target, "floor_timeout")

    # startup ---------------------------------------------------------------

    def begin(self) -> str:
        """Boot. Returns the state to enter."""
        return self._to(INTRO, "boot")

    def intro_spoken(self) -> str:
        """The introduction has been queued. Wait for the user rather than navigating."""
        if self._auto_navigate:
            return self.start_navigation()
        return self._open_floor(STARTUP_LISTENING, "intro_spoken", timeout=STARTUP_TIMEOUT_S)

    def start_navigation(self) -> str:
        self.navigation_running = True
        self._asked_at = 0.0
        self._resume_to = NAVIGATION_ACTIVE
        return self._to(NAVIGATION_ACTIVE, "start_navigation")

    def stop_navigation(self) -> str:
        self.navigation_running = False
        return self._open_floor(STARTUP_LISTENING, "stop_navigation", timeout=STARTUP_TIMEOUT_S)

    # wake / command --------------------------------------------------------

    def wake(self) -> str:
        """The wake phrase was heard. Enter a real listening state."""
        self._resume_to = NAVIGATION_ACTIVE if self.navigation_running else STARTUP_LISTENING
        return self._open_floor(COMMAND_LISTENING, "wake_word")

    def open_settings(self) -> str:
        return self._open_floor(SETTINGS_MENU, "settings_requested")

    def command_done(self) -> str:
        """A command finished. Return to where we came from."""
        self._asked_at = 0.0
        target = NAVIGATION_ACTIVE if self.navigation_running else STARTUP_LISTENING
        if target == STARTUP_LISTENING:
            return self._open_floor(STARTUP_LISTENING, "command_done",
                                    timeout=STARTUP_TIMEOUT_S)
        return self._to(target, "command_done")

    # face registration -----------------------------------------------------

    def ask_registration(self) -> str:
        """An unknown face has been stable long enough. Ask, and WAIT."""
        self._resume_to = NAVIGATION_ACTIVE if self.navigation_running else STARTUP_LISTENING
        return self._open_floor(FACE_REGISTRATION_LISTENING, "unknown_face_stable")

    def registration_confirmed(self) -> str:
        return self._open_floor(FACE_NAME_LISTENING, "registration_yes")

    def registration_finished(self) -> str:
        self._asked_at = 0.0
        return self._to(self._resume_to, "registration_finished")

    # safety ----------------------------------------------------------------

    def safety_override(self) -> str:
        """A critical hazard, from ANY state.

        Remembers where to go back to, including mid-conversation — the user was answering a
        question and is owed the rest of that conversation once they are safe. Re-entering the
        override from within itself must not overwrite that memory with SAFETY_OVERRIDE.
        """
        if self._state != SAFETY_OVERRIDE:
            self._interrupted = self._state
            self._interrupted_at = self._asked_at
        return self._to(SAFETY_OVERRIDE, "critical_hazard")

    def safety_cleared(self) -> str:
        """Return to the state the hazard interrupted, floor timer and all."""
        prev = getattr(self, "_interrupted", None)
        if prev is None:
            return self._to(NAVIGATION_ACTIVE if self.navigation_running
                            else STARTUP_LISTENING, "safety_cleared")
        self._asked_at = getattr(self, "_interrupted_at", 0.0)
        self._interrupted = None
        return self._to(prev, "safety_cleared")

    # -- reporting -----------------------------------------------------------------------

    def snapshot(self) -> dict:
        return {
            "state": self.state,
            "holds_floor": self.holds_floor,
            "suppress_routine_speech": self.suppress_routine_speech,
            "navigation_running": self.navigation_running,
            "seconds_waiting": round(self.seconds_waiting(), 2),
            "transitions": len(self.transitions),
        }
