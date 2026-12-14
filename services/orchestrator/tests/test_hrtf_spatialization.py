"""Real, executed tests for apply_hrtf_spatialization against the actual bundled MIT KEMAR
dataset — not mocked, since slab is a real, working, offline-capable dependency (see
requirements.txt). The sidedness tests exist specifically because a sign-convention mismatch
between this codebase's azimuth convention and slab's raw data was found and fixed during
development — see the method's own docstring — and a safety feature that tells a blind user
the wrong side is worse than not having it at all.
"""
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import audio


@pytest.fixture(scope="module")
def mixer():
    m = audio.TTSMixer()
    m.offline_engine = None
    return m


@pytest.fixture(scope="module")
def broadband_signal():
    # Broadband (like real speech), not a pure tone -- front/back and elevation cues are
    # spectral-notch effects that a single frequency can't exercise. See the correlation test
    # below, which specifically documents why a pure tone would understate the real difference.
    rng = np.random.default_rng(0)
    return (rng.standard_normal(4410) * 0.3).astype(np.float64)  # 100ms @ 44.1kHz


def test_hrtf_dataset_actually_loaded(mixer):
    """If this fails, every other test in this file is meaningless -- confirms the real,
    measured dataset loaded rather than silently testing the None-fallback path.
    """
    assert mixer._hrtf is not None, "HRTF dataset failed to load; check `slab` is installed"
    assert mixer._hrtf.n_sources > 500  # the real KEMAR set has 710


def test_returns_none_gracefully_when_hrtf_unavailable(broadband_signal):
    m = audio.TTSMixer()
    m.offline_engine = None
    m._hrtf = None  # simulate the dependency being unavailable
    result = m.apply_hrtf_spatialization(broadband_signal, azimuth_deg=45, sample_rate=44100)
    assert result is None  # caller is expected to fall back to apply_spatial_panning on this


def test_returns_stereo_int16_array(mixer, broadband_signal):
    result = mixer.apply_hrtf_spatialization(broadband_signal, azimuth_deg=30, sample_rate=44100)
    assert result is not None
    assert result.ndim == 2 and result.shape[1] == 2
    assert result.dtype == np.int16
    assert len(result) > 0


def test_front_and_directly_behind_are_genuinely_different(mixer, broadband_signal):
    """The core claim of this feature: apply_spatial_panning cannot distinguish these two
    directions at all (both are "azimuth 0" to a pure left-right model). Real HRTF can, because
    it captures real spectral filtering differences, not just interaural level/time.
    """
    front = mixer.apply_hrtf_spatialization(broadband_signal, azimuth_deg=0, elevation_deg=0)
    behind = mixer.apply_hrtf_spatialization(broadband_signal, azimuth_deg=180, elevation_deg=0)
    n = min(len(front), len(behind))
    assert not np.array_equal(front[:n], behind[:n])
    correlation = np.corrcoef(front[:n, 0].astype(np.float64), behind[:n, 0].astype(np.float64))[0, 1]
    assert correlation < 0.98, (
        f"front and behind correlate at {correlation:.4f} -- too similar to demonstrate real "
        f"front/back disambiguation, which is the entire point of this feature over the old panner"
    )


def test_old_panner_cannot_distinguish_anything_beyond_90_degrees(mixer, broadband_signal):
    """Documents, empirically, exactly what apply_hrtf_spatialization is an upgrade over — not
    a claim about the old function, a measurement of it. apply_spatial_panning's own pan formula
    is `clip((azimuth+90)/180, 0, 1)`, which saturates for any |azimuth| > 90: the left/right
    *level* balance for 91 degrees (just past the right ear) and 170 degrees (almost directly
    behind) is identical — both clip to the same pan=1.0, hard-right gain split. (The two
    directions' full output arrays differ slightly in *length*, because this function's time-
    delay component does not clip the way its gain component does — found by running this test
    against full-array equality first and seeing why it failed, not assumed correct. The level
    balance, which is what actually clips, is the precise, correct claim.)
    """
    just_past_90 = mixer.apply_spatial_panning(broadband_signal.astype(np.float32), 91, 44100)
    almost_behind = mixer.apply_spatial_panning(broadband_signal.astype(np.float32), 170, 44100)

    def right_left_ratio(stereo):
        # Use only the tail, past either array's onset delay, so both are comparing
        # steady-state gain rather than the differing zero-padded lead-in.
        tail = stereo[-1000:]
        l_energy = np.sum(tail[:, 0] ** 2)
        r_energy = np.sum(tail[:, 1] ** 2)
        return l_energy, r_energy

    l_91, r_91 = right_left_ratio(just_past_90)
    l_170, r_170 = right_left_ratio(almost_behind)
    # Comparing raw energies rather than a ratio: with the left channel clipped essentially to
    # silence, a ratio (right/left) divides by a near-zero denominator and becomes numerically
    # unstable — small float noise turns into an enormous, meaningless ratio swing. The actual,
    # robust claim is simpler: both azimuths clip the left channel to (near-)silence and put
    # (nearly) all energy on the right, at the same overall level.
    assert l_91 < r_91 * 1e-6, f"expected azimuth=91's left channel near-silent, got l={l_91:.6f} r={r_91:.6f}"
    assert l_170 < r_170 * 1e-6, f"expected azimuth=170's left channel near-silent, got l={l_170:.6f} r={r_170:.6f}"
    assert r_91 == pytest.approx(r_170, rel=0.05), (
        f"expected the same right-channel level for both clipped azimuths: "
        f"91deg r_energy={r_91:.4f}, 170deg r_energy={r_170:.4f}"
    )

    # The actual point: real HRTF genuinely tells these two very different directions apart.
    hrtf_91 = mixer.apply_hrtf_spatialization(broadband_signal, azimuth_deg=91, elevation_deg=0)
    hrtf_170 = mixer.apply_hrtf_spatialization(broadband_signal, azimuth_deg=170, elevation_deg=0)
    n2 = min(len(hrtf_91), len(hrtf_170))
    assert not np.array_equal(hrtf_91[:n2], hrtf_170[:n2]), (
        "HRTF rendering of 91 degrees and 170 degrees came out identical too -- would mean this "
        "feature doesn't actually improve on the old panner's degenerate case it exists to fix"
    )


def test_elevation_changes_output(mixer, broadband_signal):
    """apply_spatial_panning has no elevation parameter at all -- this is a capability that
    did not exist before this feature, not a refinement of an existing one.
    """
    level = mixer.apply_hrtf_spatialization(broadband_signal, azimuth_deg=0, elevation_deg=0)
    above = mixer.apply_hrtf_spatialization(broadband_signal, azimuth_deg=0, elevation_deg=50)
    n = min(len(level), len(above))
    assert not np.array_equal(level[:n], above[:n])


class TestSidednessMatchesThisCodebasesExistingConvention:
    """The sign-convention bug found during development, pinned down explicitly and
    permanently: positive azimuth must mean RIGHT in this method's output, matching
    apply_spatial_panning and every existing caller's expectation -- not slab's raw convention,
    which is mirrored. If this regresses, a future change silently reintroduced a bug that would
    tell a blind user a hazard is on the opposite side from where it actually is.
    """

    def test_positive_azimuth_is_louder_in_the_right_channel(self, mixer, broadband_signal):
        result = mixer.apply_hrtf_spatialization(broadband_signal, azimuth_deg=90, elevation_deg=0)
        left_energy = np.sum(result[:, 0].astype(np.float64) ** 2)
        right_energy = np.sum(result[:, 1].astype(np.float64) ** 2)
        assert right_energy > left_energy, (
            f"azimuth=+90 (this codebase's 'hard right') produced more energy in the LEFT "
            f"channel ({left_energy:.0f} vs {right_energy:.0f}) -- the mirror-image bug this "
            f"test exists to catch."
        )

    def test_negative_azimuth_is_louder_in_the_left_channel(self, mixer, broadband_signal):
        result = mixer.apply_hrtf_spatialization(broadband_signal, azimuth_deg=-90, elevation_deg=0)
        left_energy = np.sum(result[:, 0].astype(np.float64) ** 2)
        right_energy = np.sum(result[:, 1].astype(np.float64) ** 2)
        assert left_energy > right_energy, (
            f"azimuth=-90 (this codebase's 'hard left') produced more energy in the RIGHT "
            f"channel ({right_energy:.0f} vs {left_energy:.0f}) -- the mirror-image bug this "
            f"test exists to catch."
        )

    def test_sidedness_agrees_with_the_old_panner_at_the_same_azimuth(self, mixer, broadband_signal):
        """Not just "some" left/right bias -- agreement with the function this is meant to sit
        alongside as a drop-in alternative, at an azimuth both can render.
        """
        old = mixer.apply_spatial_panning(broadband_signal.astype(np.float32), 60, 44100)
        new = mixer.apply_hrtf_spatialization(broadband_signal, azimuth_deg=60, elevation_deg=0)
        old_right_biased = np.sum(old[:, 1] ** 2) > np.sum(old[:, 0] ** 2)
        new_right_biased = np.sum(new[:, 1].astype(np.float64) ** 2) > np.sum(new[:, 0].astype(np.float64) ** 2)
        assert old_right_biased == new_right_biased == True


def test_nearest_source_lookup_handles_exact_180_boundary(mixer):
    """The library's own get_source_idx() throws ValueError on exactly +/-180 (a real bug found
    during development -- its internal normalization maps stored 180.0 to -180.0 but leaves a
    query of 180 unchanged). _nearest_hrtf_source uses spherical nearest-neighbour instead,
    specifically to not have this boundary at all.
    """
    idx = mixer._nearest_hrtf_source(180.0, 0.0)
    assert 0 <= idx < mixer._hrtf.n_sources
    position = mixer._hrtf.sources.vertical_polar[idx]
    assert abs(abs(position[0]) - 180.0) < 6.0  # within one grid step of directly behind


def test_nearest_source_lookup_handles_arbitrary_continuous_angles(mixer):
    """Real navigation bearings are continuous floats (e.g. 137.3 degrees), never conveniently
    on the ~5-degree measurement grid -- get_source_idx()'s exact-match mode would reject this.
    """
    idx = mixer._nearest_hrtf_source(137.3, 12.7)
    assert 0 <= idx < mixer._hrtf.n_sources


def test_empty_audio_returns_none(mixer):
    assert mixer.apply_hrtf_spatialization(np.array([]), azimuth_deg=0) is None
