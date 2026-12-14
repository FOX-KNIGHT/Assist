"""VOICE-06: a voice setting that does not reach the engine is a lie.

The requirement these pin: it is not enough to change `assistant.settings.speed` and say "done".
Each command must end in a real engine change that survives into the NEXT utterance.

The bug that motivated the volume half: `dynamic_emotional_prosody` computed
`min(1.0, 0.7 + urgency * 0.05)` from a hardcoded literal, so a user-set volume applied once and
was silently overwritten by the very next thing the assistant said. That is exactly the failure
that method's own docstring records having fixed for RATE and left in place for volume.

And a bug introduced while fixing it, kept here as a regression test: `set_volume` originally
called `setProperty` from the request thread. pyttsx3 engines are not thread-safe — which is why
`set_voice_profile` queues onto the worker — and measured, `set_volume(0.95)` was immediately
overwritten back to 0.8 by prosody running for a confirmation utterance already in flight.
"""
import pytest

import audio


class _FakeEngine:
    """Stands in for pyttsx3's SAPI5 engine, with the same property semantics."""

    def __init__(self):
        self.props = {"rate": 150, "volume": 0.7, "voice": "david-id"}
        self.voices = [
            type("V", (), {"id": "david-id", "name": "Microsoft David Desktop - English"})(),
            type("V", (), {"id": "zira-id", "name": "Microsoft Zira Desktop - English"})(),
        ]

    def setProperty(self, k, v):
        if k == "pitch":
            raise KeyError("unknown property pitch")
        self.props[k] = v

    def getProperty(self, k):
        if k == "voices":
            return self.voices
        if k == "pitch":
            raise KeyError("unknown property pitch")
        return self.props[k]


@pytest.fixture
def mixer():
    m = audio.TTSMixer.__new__(audio.TTSMixer)
    m.offline_engine = _FakeEngine()
    m.base_speech_rate = 150
    m.base_volume = 0.7
    m.verbosity_mode = "concise"
    return m


class TestVolumeActuallyApplies:
    def test_set_volume_moves_the_base(self, mixer):
        assert mixer.set_volume(0.9) is True
        assert mixer.base_volume == pytest.approx(0.9)

    def test_prosody_scales_from_the_user_volume_not_a_literal(self, mixer):
        """The reported bug: a hardcoded 0.7 overwrote the user's choice on the next utterance."""
        mixer.set_volume(0.9)
        mixer.dynamic_emotional_prosody(urgency=1)
        assert mixer.offline_engine.getProperty("volume") == pytest.approx(0.95)

    def test_a_quiet_setting_survives_an_urgent_utterance_proportionally(self, mixer):
        mixer.set_volume(0.3)
        mixer.dynamic_emotional_prosody(urgency=2)
        assert mixer.offline_engine.getProperty("volume") == pytest.approx(0.4)
        assert mixer.base_volume == pytest.approx(0.3), "the base is not clobbered"

    def test_the_setting_persists_across_many_utterances(self, mixer):
        mixer.set_volume(0.4)
        for _ in range(10):
            mixer.dynamic_emotional_prosody(urgency=1)
        assert mixer.base_volume == pytest.approx(0.4)
        assert mixer.offline_engine.getProperty("volume") == pytest.approx(0.45)

    def test_set_volume_does_not_touch_the_engine_from_the_calling_thread(self, mixer):
        """Regression for a bug introduced while fixing the above. pyttsx3 is not thread-safe;
        prosody on the worker is what applies the value."""
        before = mixer.offline_engine.getProperty("volume")
        mixer.set_volume(0.95)
        assert mixer.offline_engine.getProperty("volume") == before
        mixer.dynamic_emotional_prosody(urgency=0)
        assert mixer.offline_engine.getProperty("volume") == pytest.approx(0.95)

    @pytest.mark.parametrize("bad", ["loud", None, [0.5]])
    def test_garbage_is_rejected_not_applied(self, mixer, bad):
        assert mixer.set_volume(bad) is False
        assert mixer.base_volume == pytest.approx(0.7)

    def test_it_is_clamped(self, mixer):
        mixer.set_volume(4.0)
        assert mixer.base_volume == pytest.approx(1.0)
        mixer.set_volume(-2.0)
        assert mixer.base_volume == pytest.approx(0.0)

    def test_no_engine_reports_failure_rather_than_success(self, mixer):
        mixer.offline_engine = None
        assert mixer.set_volume(0.5) is False, (
            "reporting success for a property nothing will read is the quiet lie this codebase "
            "has a standing rule against"
        )


class TestRateActuallyApplies:
    def test_prosody_scales_from_the_user_rate(self, mixer):
        mixer.base_speech_rate = 200
        mixer.dynamic_emotional_prosody(urgency=1)
        assert mixer.offline_engine.getProperty("rate") == 215

    def test_the_rate_is_not_reset_to_a_literal(self, mixer):
        mixer.base_speech_rate = 110
        for _ in range(5):
            mixer.dynamic_emotional_prosody(urgency=0)
        assert mixer.offline_engine.getProperty("rate") == 110


class TestPitchIsHonest:
    def test_the_engine_genuinely_rejects_pitch(self, mixer):
        """Probed on this machine: pyttsx3's SAPI5Driver raises
        KeyError('unknown property pitch'). The fake reproduces it so the test means something."""
        with pytest.raises(KeyError):
            mixer.offline_engine.setProperty("pitch", 1.5)

    def test_set_voice_profile_has_no_pitch_parameter(self):
        import inspect
        params = inspect.signature(audio.TTSMixer.set_voice_profile).parameters
        assert "pitch" not in params, (
            "a parameter that silently did nothing would be worse than one that does not exist"
        )


class TestTheCommandsAreWired:
    """Source-level, because the router needs a live orchestrator to exercise end to end."""

    @staticmethod
    def _src():
        from pathlib import Path
        return (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")

    @pytest.mark.parametrize("phrase", [
        "faster", "slower", "louder", "quieter", "percent", "pitch", "tone",
    ])
    def test_natural_language_forms_are_handled(self, phrase):
        assert phrase in self._src(), f"no handling for {phrase!r}"

    def test_pitch_is_refused_not_confirmed(self):
        src = self._src()
        assert "Pitch is not something the speech engine on this system can change" in src

    def test_ambiguous_tone_asks_rather_than_guesses(self):
        assert "Do you mean louder, faster, or a different voice?" in self._src()

    def test_voice_names_come_from_the_engine_not_a_hardcoded_list(self):
        src = self._src()
        assert "_installed_voice_names" in src
        assert 'getProperty("voices")' in src, (
            "offering a voice that is not installed would fail at apply time"
        )

    def test_settings_check_applied_not_warnings(self):
        """set_voice_profile emits an informational gTTS note for EVERY gender request; treating
        it as failure made every voice change report as broken."""
        src = self._src()
        assert '"gender" not in res.get("applied", {})' in src
        assert '"rate" not in res.get("applied", {})' in src
