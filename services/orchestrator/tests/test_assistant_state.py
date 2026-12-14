"""VOICE-03/04/05: the assistant's conversational state machine.

The defect that motivated this file, stated once:

    The assistant asked "Do you want to register them?" and was then STRUCTURALLY DEAF to the
    answer.

`mic_listener._recognize_and_forward` dispatches an utterance only if `WakeGate.consider()` says
so, and "yes" carries no wake phrase. Unless the reply landed inside the 12-second window left
open by an earlier "hey assistant", it was dropped with `Ignored (no wake word)` and never reached
the orchestrator. The registration dialogue then sat in AWAITING_CONFIRM until it timed out.

`holds_floor` is the property that fixes it: an utterance is addressed to the assistant if it
carries the wake phrase OR if the assistant just asked a question. Only the first half had any
representation before.
"""
import pytest

import assistant_state as st
from assistant_state import AssistantStateMachine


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
def sm(clock):
    return AssistantStateMachine(clock=clock)


class TestStartupIsInteractive:
    """PART 4: introduce, then WAIT. Do not start navigating at someone who has not asked."""

    def test_boot_does_not_start_navigation(self, sm):
        sm.begin()
        sm.intro_spoken()
        assert sm.state == st.STARTUP_LISTENING
        assert sm.navigation_running is False

    def test_the_startup_menu_holds_the_floor(self, sm):
        """So the user's "start navigation" is heard without a wake phrase first."""
        sm.begin()
        sm.intro_spoken()
        assert sm.holds_floor is True

    def test_routine_narration_is_silent_before_navigation_starts(self, sm):
        sm.begin()
        sm.intro_spoken()
        assert sm.may_speak(st.NAVIGATION) is False
        assert sm.may_speak(st.SAFETY_CRITICAL) is True, "a hazard is never held back"

    def test_start_navigation_command_transitions(self, sm):
        sm.begin()
        sm.intro_spoken()
        sm.start_navigation()
        assert sm.state == st.NAVIGATION_ACTIVE
        assert sm.navigation_running is True
        assert sm.may_speak(st.NAVIGATION) is True

    def test_auto_navigate_restores_the_old_behaviour_for_anyone_who_wants_it(self, clock):
        sm = AssistantStateMachine(clock=clock, auto_navigate=True)
        sm.begin()
        sm.intro_spoken()
        assert sm.state == st.NAVIGATION_ACTIVE

    def test_the_startup_menu_does_not_time_out_into_navigation(self, sm, clock):
        """Timing out of a menu the user never answered must not silently begin narrating."""
        sm.begin()
        sm.intro_spoken()
        clock.advance(st.STARTUP_TIMEOUT_S + 1)
        assert sm.state == st.STARTUP_LISTENING
        assert sm.navigation_running is False


class TestTheFloor:
    """The property mic_listener needs, in every state that should have it."""

    def test_navigation_alone_does_not_hold_the_floor(self, sm):
        sm.start_navigation()
        assert sm.holds_floor is False, (
            "otherwise every passing remark would be routed to the intent router"
        )

    @pytest.mark.parametrize("enter", [
        lambda s: s.wake(),
        lambda s: s.open_settings(),
        lambda s: s.ask_registration(),
        lambda s: s.registration_confirmed(),
    ])
    def test_every_question_holds_the_floor(self, sm, enter):
        sm.start_navigation()
        enter(sm)
        assert sm.holds_floor is True

    def test_the_floor_is_released_on_timeout(self, sm, clock):
        """A question asked into an empty room must not leave the system treating the user's next
        unrelated sentence as an answer."""
        sm.start_navigation()
        sm.ask_registration()
        assert sm.holds_floor is True
        clock.advance(st.FLOOR_TIMEOUT_S + 1)
        assert sm.holds_floor is False
        assert sm.state == st.NAVIGATION_ACTIVE

    def test_reading_the_state_applies_the_timeout(self, sm, clock):
        """Not only when something calls a transition — otherwise a dialogue nobody polls stays
        'waiting' forever and the mic keeps routing unrelated speech into it."""
        sm.start_navigation()
        sm.wake()
        clock.advance(st.FLOOR_TIMEOUT_S + 1)
        assert sm.state == st.NAVIGATION_ACTIVE


class TestWakeToCommand:
    """PART 2: the wake word must enter a real listening state."""

    def test_wake_enters_command_listening(self, sm):
        sm.start_navigation()
        sm.wake()
        assert sm.state == st.COMMAND_LISTENING
        assert sm.holds_floor is True

    def test_a_command_returns_to_navigation(self, sm):
        sm.start_navigation()
        sm.wake()
        sm.command_done()
        assert sm.state == st.NAVIGATION_ACTIVE

    def test_a_command_before_navigation_returns_to_the_startup_menu(self, sm):
        sm.begin()
        sm.intro_spoken()
        sm.wake()
        sm.command_done()
        assert sm.state == st.STARTUP_LISTENING
        assert sm.holds_floor is True, "the menu is still waiting for a choice"


class TestFaceRegistrationConversation:
    """PART 3: yes / no / timeout, as states rather than as hope."""

    def test_yes_moves_to_the_name_prompt(self, sm):
        sm.start_navigation()
        sm.ask_registration()
        sm.registration_confirmed()
        assert sm.state == st.FACE_NAME_LISTENING
        assert sm.holds_floor is True

    def test_finishing_returns_to_navigation(self, sm):
        sm.start_navigation()
        sm.ask_registration()
        sm.registration_confirmed()
        sm.registration_finished()
        assert sm.state == st.NAVIGATION_ACTIVE
        assert sm.holds_floor is False

    def test_no_answer_at_the_name_prompt_times_out_safely(self, sm, clock):
        sm.start_navigation()
        sm.ask_registration()
        sm.registration_confirmed()
        clock.advance(st.FLOOR_TIMEOUT_S + 1)
        assert sm.state == st.NAVIGATION_ACTIVE, "must not get stuck forever"

    def test_navigation_narration_is_held_during_the_conversation(self, sm):
        sm.start_navigation()
        sm.ask_registration()
        assert sm.suppress_routine_speech is True
        assert sm.may_speak(st.NAVIGATION) is False
        assert sm.may_speak(st.CONVERSATION) is True


class TestSafetyAlwaysWins:
    """The one rule that must never acquire an exception."""

    @pytest.mark.parametrize("enter", [
        lambda s: s.wake(),
        lambda s: s.ask_registration(),
        lambda s: s.registration_confirmed(),
        lambda s: s.open_settings(),
        lambda s: s.intro_spoken(),
    ])
    def test_a_hazard_may_be_spoken_from_every_conversational_state(self, sm, enter):
        sm.begin()
        enter(sm)
        assert sm.may_speak(st.SAFETY_CRITICAL) is True
        assert sm.may_speak(st.SAFETY_WARNING) is True

    def test_an_override_returns_to_the_interrupted_conversation(self, sm):
        """The user was answering a question and is owed the rest of that conversation."""
        sm.start_navigation()
        sm.ask_registration()
        sm.safety_override()
        assert sm.state == st.SAFETY_OVERRIDE
        sm.safety_cleared()
        assert sm.state == st.FACE_REGISTRATION_LISTENING
        assert sm.holds_floor is True, "the floor survives the hazard"

    def test_re_entering_the_override_does_not_lose_the_interrupted_state(self, sm):
        sm.start_navigation()
        sm.ask_registration()
        sm.safety_override()
        sm.safety_override()          # a second hazard before the first cleared
        sm.safety_cleared()
        assert sm.state == st.FACE_REGISTRATION_LISTENING, (
            "the second override must not record SAFETY_OVERRIDE as the thing to return to"
        )

    def test_diagnostics_are_never_spoken(self, sm):
        sm.start_navigation()
        assert sm.may_speak(st.DIAGNOSTIC) is False


class TestCategories:
    """PART 7: user-facing categories map onto the arbiter's arbitration kinds."""

    def test_every_category_maps_to_an_arbiter_kind(self):
        import speech_arbiter as sa
        assert st.arbiter_kind(st.SAFETY_CRITICAL) == sa.CRITICAL
        assert st.arbiter_kind(st.CONVERSATION) == sa.INTERACTION
        assert st.arbiter_kind(st.NAVIGATION) == sa.NAVIGATION
        assert st.arbiter_kind(st.SYSTEM) == sa.INFORMATION

    def test_conversation_outranks_navigation_but_not_safety(self):
        order = st.CATEGORY_ORDER
        assert order.index(st.SAFETY_CRITICAL) < order.index(st.CONVERSATION)
        assert order.index(st.CONVERSATION) < order.index(st.NAVIGATION)

    def test_an_unknown_category_degrades_to_navigation_not_to_critical(self):
        """A typo must not manufacture a hazard."""
        import speech_arbiter as sa
        assert st.arbiter_kind("nonsense") == sa.NAVIGATION


class TestInstrumentation:
    def test_transitions_are_recorded_with_a_reason(self, sm):
        sm.begin()
        sm.intro_spoken()
        sm.start_navigation()
        reasons = [t[3] for t in sm.transitions]
        assert "boot" in reasons and "start_navigation" in reasons

    def test_snapshot_reports_what_the_endpoint_publishes(self, sm):
        sm.start_navigation()
        sm.ask_registration()
        snap = sm.snapshot()
        assert snap["state"] == st.FACE_REGISTRATION_LISTENING
        assert snap["holds_floor"] is True
        assert snap["navigation_running"] is True
