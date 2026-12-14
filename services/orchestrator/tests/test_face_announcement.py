"""FACE-04: what the user actually HEARS when a face is recognised.

Three defects, all downstream of recognition working at all, and none of them visible from the
recognition result:

1. The identity was written into `output_text` — the websocket reply and the caregiver's
   dashboard — and nowhere else. SPEECH-01 deliberately severed the spoken sentence from the
   telemetry string, so a feature whose entire purpose is telling a blind user who is in front of
   them was delivered exclusively to a screen they cannot see.

2. The recognised name overwrote the detection's `label`, which `speech_composer` declines into an
   article. "Move slightly right to avoid an ayush."

3. The registration question was queued as NAVIGATION, which is single-slot by design — so the
   next routine observation could supersede it while the dialogue moved to AWAITING_CONFIRM and
   waited twenty seconds for the answer to a question that was never spoken.
"""
import pytest

import speech_arbiter as sa
import speech_composer
from speech_arbiter import Arbiter, SpeechEvent


def _person(**kw):
    det = {"label": "person", "hazard_level": 1, "depth_m": 2.4, "lateral_m": 0.5,
           "depth_from_real_intrinsics": True}
    det.update(kw)
    return det


class TestTheNameDoesNotCorruptTheHazardSentence:
    """Defect 2. The grammar of an obstacle warning has no slot for a proper noun."""

    def test_a_recognised_person_is_still_described_as_a_person(self):
        sentence = speech_composer.compose([_person(person_name="Ayush")])
        assert "a person" in sentence.lower()
        assert "ayush" not in sentence.lower(), (
            "the identity belongs in its own utterance, not declined into 'an ayush'"
        )

    def test_the_article_helper_would_have_mangled_a_name(self):
        """The mechanism, pinned so the reason for the separate field is not lost."""
        assert speech_composer._with_article("Ayush") == "an ayush"
        assert speech_composer._with_article("Rahul") == "a rahul"

    def test_a_plain_person_detection_is_unaffected(self):
        assert "a person" in speech_composer.compose([_person()]).lower()


class TestTheNameIsSpokenAsItsOwnUtterance:
    """Defect 1, at the level this suite can reach: the classification the announcement uses."""

    def test_an_identity_announcement_is_dropped_by_a_critical_hazard(self):
        """INFORMATION, not INTERACTION. An INTERACTION item survives preemption and would be
        spoken AHEAD of a collision warning; no name is worth that delay."""
        a = Arbiter()
        greeting = SpeechEvent("Rahul is approaching.", urgency=1, kind=sa.INFORMATION)
        hazard = SpeechEvent("Vehicle directly ahead.", urgency=5, kind=sa.CRITICAL)
        keep, drop = a.drop_for(hazard, [greeting])
        assert greeting in drop
        assert keep == []

    def test_routine_guidance_does_NOT_discard_an_identity_announcement(self):
        """The single-slot navigation rule applies to navigation observations only — otherwise a
        name would be wiped by the next ordinary frame and never heard at all."""
        a = Arbiter()
        greeting = SpeechEvent("Rahul is approaching.", urgency=1, kind=sa.INFORMATION)
        routine = SpeechEvent("Move slightly right to avoid a chair.", urgency=1,
                              kind=sa.NAVIGATION)
        keep, drop = a.drop_for(routine, [greeting])
        assert greeting in keep and drop == []


class TestTheDialogueSurvivesUntilItIsAnswered:
    """Defect 3. A question that has been asked out loud must not be silently withdrawn."""

    def test_a_registration_question_is_not_superseded_by_routine_speech(self):
        a = Arbiter()
        question = SpeechEvent("Do you want to register them?", urgency=2,
                               kind=sa.INTERACTION, generated_ts=100.0)
        a.admit(question)
        routine = SpeechEvent("Path clear.", urgency=1, kind=sa.NAVIGATION, generated_ts=100.2)
        a.admit(routine)
        keep, drop = a.drop_for(routine, [question])
        assert question in keep and drop == []
        assert a.should_speak(question, now=100.5)[0] is True

    def test_a_registration_question_survives_a_critical_hazard(self):
        """It is a conversation the user is now part of; the hazard is spoken first by urgency,
        but the question is not thrown away."""
        a = Arbiter()
        question = SpeechEvent("What is their name?", urgency=2, kind=sa.INTERACTION)
        hazard = SpeechEvent("Stop.", urgency=5, kind=sa.CRITICAL)
        keep, _drop = a.drop_for(hazard, [question])
        assert question in keep

    def test_interaction_outlives_navigation(self):
        """A dialogue turn has to survive long enough for a person to answer it."""
        assert SpeechEvent.EXPIRY_S[sa.INTERACTION] > SpeechEvent.EXPIRY_S[sa.NAVIGATION]
        assert SpeechEvent.EXPIRY_S[sa.INTERACTION] > SpeechEvent.EXPIRY_S[sa.INFORMATION]


class TestTheWiringIsActuallyThere:
    """Signatures, so the passthrough cannot be quietly dropped in a refactor."""

    def test_generate_speech_accepts_a_kind(self):
        import inspect

        import audio
        assert "kind" in inspect.signature(audio.TTSMixer.generate_speech).parameters

    def test_main_announces_the_name_and_does_not_overwrite_the_label(self):
        """Read as source: the announcement lives on an async path that needs a live sidecar, a
        TTS engine and an event loop, and asserting on the strings is the honest scope of a unit
        test here. The behaviour above is what is actually exercised."""
        from pathlib import Path
        src = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
        assert 'f"{f_name} is approaching."' in src
        assert 'largest_person["person_name"] = _last_face_name' in src
        assert 'largest_person["label"] = _last_face_name' not in src, (
            "overwriting the label is what produced 'avoid an ayush'"
        )
