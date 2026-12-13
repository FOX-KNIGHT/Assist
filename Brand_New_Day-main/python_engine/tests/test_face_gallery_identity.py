"""FACE-03: an unrecognised person must stay unrecognised.

The bug these exist for, stated once:

    Every person put in front of the camera was announced as "Ayush", and no unknown face ever
    triggered the registration dialogue.

Neither symptom was in the recognition LOGIC. `embedder.py` returned InsightFace's raw
`f.embedding` (L2 norm ~25) where `gallery.py` compares with a bare dot product against
`ANNOUNCE_T = 0.6074` -- a threshold that is only a cosine similarity when both vectors are unit
length. With raw vectors the same dot product came out at roughly ||a||*||b||*cos = 619*cos, so
the effective cosine threshold was 0.6074/619 = 0.00098. Any face not actively ANTI-correlated
with the enrolled one cleared it, the only enrolled identity won every argmax, and "unknown"
became unreachable -- which is why the registration flow never fired either.

These tests are written against the gallery directly, with synthetic unit vectors standing in for
embeddings, because the property under test is arithmetic and does not need a face.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pytest

# gallery.py lives in the face-recognition sidecar, which runs in its own venv (Python 3.13,
# numpy 2.5) because InsightFace's pins conflict with this one's pybind11 ABI. gallery.py itself
# imports nothing beyond numpy and the stdlib, so it is importable here -- and it SHOULD be tested
# here, because a sidecar with no test suite of its own is exactly how this bug survived.
_SVC = Path(__file__).resolve().parents[2] / "face_recognition_service"
if str(_SVC) not in sys.path:
    sys.path.insert(0, str(_SVC))

gallery_mod = pytest.importorskip("gallery", reason="face_recognition_service not present")
Gallery = gallery_mod.Gallery


# InsightFace's raw embeddings measure ~25 on this model; the value is taken from the real
# gallery.json this bug was found in (L2 norm 24.8811).
RAW_SCALE = 24.88


def _vec(seed: int) -> np.ndarray:
    """A deterministic unit vector standing in for one face's embedding."""
    rng = np.random.default_rng(seed)
    v = rng.normal(size=512).astype(np.float32)
    return v / np.linalg.norm(v)


def _like(base: np.ndarray, cos: float, seed: int) -> np.ndarray:
    """A unit vector at approximately `cos` cosine similarity to `base`.

    Used to synthesise "the same person again" (high cos) and "somebody else" (low cos) without
    needing two real faces.
    """
    rng = np.random.default_rng(seed)
    perp = rng.normal(size=512).astype(np.float32)
    perp -= base * float(perp @ base)            # component orthogonal to base
    perp /= np.linalg.norm(perp)
    v = cos * base + np.sqrt(max(0.0, 1.0 - cos * cos)) * perp
    return (v / np.linalg.norm(v)).astype(np.float32)


@pytest.fixture
def ayush():
    return _vec(1)


@pytest.fixture
def g(ayush):
    gal = Gallery()
    gal.add(pid="ayush", name="Ayush", embedding=ayush, approved=True)
    return gal


class TestTheReportedBug:
    """"Almost every person is recognised as Ayush." """

    def test_a_different_person_is_UNKNOWN_not_the_only_enrolled_identity(self, g, ayush):
        stranger = _like(ayush, 0.05, seed=99)      # a plausible different-identity similarity
        state, person, score = g.match(stranger)
        assert state == "unknown"
        assert person is None, "a near-miss must not become an identity"
        assert score < g.announce_t

    def test_the_old_raw_scale_would_have_matched_and_now_does_not(self, g, ayush):
        """The regression itself, at the exact scale that caused it.

        A raw-magnitude probe used to score ~31 against a 0.6074 threshold. If someone ever
        reverts `embedder.py` to `f.embedding`, this is the test that fails.
        """
        stranger_raw = _like(ayush, 0.05, seed=99) * RAW_SCALE
        old_style_score = float(np.asarray(g.people["ayush"].embeddings[0]) @ stranger_raw)
        assert old_style_score > 1.0, "precondition: raw scale really does blow past the threshold"

        state, person, score = g.match(stranger_raw)
        assert state == "unknown", "the gallery must normalise the probe, not trust its scale"
        assert person is None
        assert score == pytest.approx(0.05, abs=0.02)

    def test_an_unknown_face_reports_how_close_it_came(self, g, ayush):
        """`unknown` with a score of 0.0 is indistinguishable from an empty gallery, and the
        five-second dwell in face_registration.py needs to tell those apart."""
        _state, _p, score = g.match(_like(ayush, 0.31, seed=7))
        assert score == pytest.approx(0.31, abs=0.02)
        assert score > 0.0


class TestKnownPeopleStillWork:
    """A fix that made everyone unknown would be no better than the bug."""

    def test_the_same_person_is_recognised(self, g, ayush):
        state, person, score = g.match(_like(ayush, 0.78, seed=3))
        assert state == "known"
        assert person.name == "Ayush"
        assert score >= g.announce_t

    def test_an_identical_embedding_scores_one(self, g, ayush):
        _s, _p, score = g.match(ayush)
        assert score == pytest.approx(1.0, abs=1e-4)

    def test_a_raw_scale_probe_of_the_SAME_person_still_matches(self, g, ayush):
        """Normalising must not break the legitimate case it was introduced for."""
        state, person, _score = g.match(_like(ayush, 0.78, seed=3) * RAW_SCALE)
        assert state == "known" and person.name == "Ayush"


class TestMultipleIdentities:
    def test_each_person_matches_themselves_and_not_the_first_enrolled(self, ayush):
        rahul, priya = _vec(2), _vec(3)
        gal = Gallery()
        for pid, name, emb in (("a", "Ayush", ayush), ("r", "Rahul", rahul), ("p", "Priya", priya)):
            gal.add(pid=pid, name=name, embedding=emb, approved=True)

        for name, emb, seed in (("Ayush", ayush, 11), ("Rahul", rahul, 12), ("Priya", priya, 13)):
            state, person, _ = gal.match(_like(emb, 0.80, seed=seed))
            assert state == "known" and person.name == name

    def test_a_fourth_stranger_matches_nobody(self, ayush):
        gal = Gallery()
        for pid, name, emb in (("a", "Ayush", ayush), ("r", "Rahul", _vec(2))):
            gal.add(pid=pid, name=name, embedding=emb, approved=True)
        state, person, _ = gal.match(_vec(500))
        assert state == "unknown" and person is None

    def test_candidates_are_ranked_one_row_per_person(self, ayush):
        """Five embeddings of one person must not fill the candidate list and hide the rivals."""
        gal = Gallery()
        for i in range(4):
            gal.add(pid="a", name="Ayush", embedding=_like(ayush, 0.9, seed=20 + i), approved=True)
        gal.add(pid="r", name="Rahul", embedding=_vec(2), approved=True)
        d = gal.match_detail(ayush)
        assert [c["pid"] for c in d["candidates"]] == ["a", "r"]
        assert d["margin"] is not None


class TestTheStoredGalleryIsRepaired:
    @staticmethod
    def _legacy_file(tmp_path, emb):
        """A gallery.json exactly as the old code wrote it: raw, unnormalised embeddings."""
        data = {"ayush": {
            "pid": "ayush", "name": "Ayush", "intro_text": "", "approved": True,
            "embeddings": [(emb * RAW_SCALE).tolist()], "last_seen": 0.0, "seen_count": 0,
        }}
        path = tmp_path / "gallery.json"
        path.write_text(json.dumps(data))
        return path

    def test_load_normalises_embeddings_written_by_the_old_code(self, tmp_path, ayush):
        """A stale gallery.json must not be able to reintroduce the bug."""
        gal = Gallery.load(self._legacy_file(tmp_path, ayush))
        stored = np.asarray(gal.people["ayush"].embeddings[0])
        assert np.linalg.norm(stored) == pytest.approx(1.0, abs=1e-5)

        state, _p, _s = gal.match(_like(ayush, 0.05, seed=99))
        assert state == "unknown", "repaired on load, so an old file behaves like a new one"

    def test_repairing_preserves_the_enrolment(self, tmp_path, ayush):
        """Normalisation only changes magnitude, so nobody has to re-register."""
        gal = Gallery.load(self._legacy_file(tmp_path, ayush))
        state, person, _ = gal.match(_like(ayush, 0.80, seed=44))
        assert state == "known" and person.name == "Ayush"

    def test_every_matrix_row_is_unit_length(self, g, ayush):
        g.add(pid="r", name="Rahul", embedding=_vec(2) * RAW_SCALE, approved=True)
        g._rebuild_matrix()
        norms = np.linalg.norm(g._mat, axis=1)
        assert np.allclose(norms, 1.0, atol=1e-5)


class TestApprovalGateSurvives:
    def test_an_unapproved_match_is_seen_never_known(self, ayush):
        gal = Gallery()
        gal.add(pid="x", name="Stranger", embedding=ayush, approved=False)
        state, person, _ = gal.match(_like(ayush, 0.85, seed=5))
        assert state == "seen"
        assert person.name == "Stranger", "the caller needs the pid for its cooldown"

    def test_approve_promotes_to_known(self, ayush):
        gal = Gallery()
        gal.add(pid="x", name="Rahul", embedding=ayush, approved=False)
        assert gal.approve("x") is True
        state, _p, _s = gal.match(_like(ayush, 0.85, seed=5))
        assert state == "known"


class TestDegenerateInput:
    def test_an_empty_gallery_is_unknown_and_does_not_raise(self):
        d = Gallery().match_detail(_vec(1))
        assert d["state"] == "unknown" and d["score"] == 0.0 and d["candidates"] == []

    def test_a_zero_embedding_produces_no_nan(self, g):
        """A NaN row would propagate into every score and take out the whole gallery, where a
        zero row simply matches nothing."""
        d = g.match_detail(np.zeros(512, dtype=np.float32))
        assert not np.isnan(d["score"])
        assert d["state"] == "unknown"

    def test_the_diagnostic_reports_the_probe_scale(self, g, ayush):
        """The one number that would have identified this bug on sight."""
        d = g.match_detail(ayush * RAW_SCALE)
        assert d["probe_norm"] == pytest.approx(RAW_SCALE, abs=0.01)
        assert d["threshold"] == g.announce_t
