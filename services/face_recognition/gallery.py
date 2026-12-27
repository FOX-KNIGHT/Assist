"""The gallery: who we know, and how confidently.

Two design rules, both load-bearing:

1. TWO THRESHOLDS. Announcing a name is reversible; writing a new embedding
   into someone's template is not. So enrolling requires a much higher score
   than announcing. This is what stops gallery drift -- one confident
   mismatch poisoning a template and compounding.

2. PROVISIONAL BY DEFAULT. Anyone can claim to be anyone. Passively captured
   people are provisional until a caregiver approves them. Until then we will
   say "you have met this person before" but never assert a name.

3. EVERY EMBEDDING IS UNIT LENGTH, ENFORCED HERE (FACE-03). The thresholds
   below are cosine similarities, and a bare dot product only equals cosine
   similarity for unit vectors. `embedder.py` used to hand over InsightFace's
   RAW embedding (L2 norm ~25), which multiplied every score by ~619 and made
   the effective threshold 0.00098 instead of 0.6074 -- so every face matched
   the first enrolled person and nothing was ever "unknown".

   The producer is fixed, but this class no longer TRUSTS it. A gallery.json
   written by the old code is still on disk, and a stale file must not be able
   to silently reintroduce the bug. Normalising is lossless for direction, so
   repairing an old file preserves the enrolment rather than discarding it.

Gallery is tiny (20-60 people), so matching is a brute-force dot product over
a stacked array. No index, no vector DB -- at this scale they are slower.

Source: R3Nexe/face_recognition_SIH (adapted for BlindAssistant sidecar)
"""

import json
import threading
import time
import uuid
import numpy as np
from dataclasses import dataclass, field, asdict
from pathlib import Path

# ---------------------------------------------------------------------------
# Thresholds (egocentric condition, 0.1% FAR — preliminary 5-person set).
# Re-calibrate with run_calibration.py before demo:
#   uv run run_calibration.py data/portrait
#   uv run run_calibration.py data/egocentric
# Paste the printed threshold here.
# ---------------------------------------------------------------------------
ANNOUNCE_T: float = 0.6074   # announce name if approved AND score >= this
ENROLL_T: float   = 0.6137   # write new embedding into template if score >= this
MAX_EMB: int      = 5        # embeddings kept per person (oldest dropped)


def _unit(v) -> np.ndarray:
    """L2-normalise to a float32 unit vector. FACE-03.

    Zero or non-finite vectors are returned as zeros so NaN/Inf never poison
    gallery cosine similarity scores or crash JSON serialization.
    """
    a = np.asarray(v, dtype=np.float32)
    if not np.all(np.isfinite(a)):
        return np.zeros_like(a)
    n = float(np.linalg.norm(a))
    if not np.isfinite(n) or n <= 1e-8:
        return np.zeros_like(a)
    return a / n


@dataclass
class Person:
    pid: str
    name: str
    intro_text: str = ""            # stored verbatim, never parsed
    approved: bool = False          # caregiver must call approve() explicitly
    embeddings: list = field(default_factory=list)   # list of list[float]
    last_seen: float = 0.0
    seen_count: int = 0


class Gallery:
    def __init__(
        self,
        announce_t: float = ANNOUNCE_T,
        enroll_t: float = ENROLL_T,
    ):
        self._lock = threading.RLock()
        self._save_lock = threading.Lock()
        self.people: dict[str, Person] = {}
        self.announce_t = announce_t
        self.enroll_t = enroll_t
        self._dirty = True
        self._mat: np.ndarray | None = None   # (N, 512) stacked embeddings
        self._owner: list[str] = []           # row index -> pid

    # ------------------------------------------------------------------
    # Building / persistence
    # ------------------------------------------------------------------

    def add(
        self,
        pid: str,
        name: str,
        embedding: np.ndarray,
        intro_text: str = "",
        approved: bool = False,
    ) -> None:
        """Add or update a person with their first embedding.

        approved=False by default — a caregiver must call approve(pid) to
        allow the system to announce names. This closes the elder-impersonation
        vector: a stranger who claims to be a family member is enrolled as
        provisional and the device never asserts their name.
        """
        with self._lock:
            embedding = _unit(embedding)          # FACE-03
            if pid in self.people:
                p = self.people[pid]
                p.embeddings.append(embedding.tolist())
                if len(p.embeddings) > MAX_EMB:
                    p.embeddings.pop(0)
            else:
                p = Person(
                    pid=pid,
                    name=name,
                    intro_text=intro_text,
                    approved=approved,
                    embeddings=[embedding.tolist()],
                )
                self.people[pid] = p
            self._dirty = True

    def approve(self, pid: str) -> bool:
        """Mark a person as caregiver-approved. Returns True if found."""
        with self._lock:
            if pid not in self.people:
                return False
            self.people[pid].approved = True
            return True

    def remove(self, pid: str) -> bool:
        """Remove a person from the gallery safely."""
        with self._lock:
            if pid not in self.people:
                return False
            del self.people[pid]
            self._dirty = True
            return True

    def save(self, path: str | Path) -> None:
        # Serialize snapshot + write + fsync + replace so older requests can never overwrite newer writes.
        import os
        with self._save_lock:
            with self._lock:
                data = {pid: asdict(p) for pid, p in self.people.items()}
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:6]}.tmp")
            with tmp.open("w", encoding="utf-8") as fh:
                fh.write(json.dumps(data, indent=2, ensure_ascii=False))
                fh.flush()
                os.fsync(fh.fileno())
            tmp.replace(target)

    @classmethod
    def load(cls, path: str | Path, **kwargs) -> "Gallery":
        g = cls(**kwargs)
        p = Path(path)
        if not p.exists():
            return g
        data = json.loads(p.read_text(encoding="utf-8"))
        for pid, d in data.items():
            person = Person(**d)
            # FACE-03: repair embeddings written before the producer was fixed.
            # Direction is preserved, so an existing enrolment stays valid and
            # nobody has to re-register.
            person.embeddings = [_unit(e).tolist() for e in person.embeddings]
            g.people[pid] = person
        g._dirty = True
        return g

    # ------------------------------------------------------------------
    # Matching
    # ------------------------------------------------------------------

    def _rebuild_matrix(self) -> None:
        if not self.people:
            self._mat = None
            self._owner = []
            self._dirty = False
            return
        rows, owners = [], []
        for pid, p in self.people.items():
            for emb in p.embeddings:
                rows.append(emb)
                owners.append(pid)
        self._mat = np.array(rows, dtype=np.float32)   # (N, 512)
        self._owner = owners
        self._dirty = False

    def match_detail(self, embedding: np.ndarray) -> dict:
        """The full recognition decision, with the evidence that produced it.

        Returned so the decision can be AUDITED rather than merely trusted --
        `service.py` logs it on every call. When "everyone is Ayush" was
        happening, the one number that would have shown it instantly (a
        similarity of 619 against a threshold of 0.6074) was computed and
        thrown away. Now it is printed.

        Keys: state, pid, name, score, threshold, margin, candidates,
              probe_norm.
        """
        with self._lock:
            if self._dirty:
                self._rebuild_matrix()
            mat = self._mat
            owners = list(self._owner)
            people_snapshot = dict(self.people)

        # FACE-03: the probe is normalised here too. Both sides of the dot
        # product must be unit length for the result to be a cosine.
        probe = np.asarray(embedding, dtype=np.float32)
        probe_norm = float(np.linalg.norm(probe))
        probe = _unit(probe)

        if mat is None or len(mat) == 0:
            return {
                "state": "unknown", "pid": None, "name": None, "score": 0.0,
                "threshold": self.announce_t, "margin": None,
                "candidates": [], "probe_norm": probe_norm,
            }

        scores = mat @ probe

        # Best score PER PERSON, not per row: a person with five embeddings
        # would otherwise occupy five of the top slots and hide every rival.
        per_person: dict[str, float] = {}
        for pid, sc in zip(owners, scores):
            sc = float(sc)
            if sc > per_person.get(pid, -2.0):
                per_person[pid] = sc
        ranked = sorted(per_person.items(), key=lambda kv: kv[1], reverse=True)

        best_pid, best_score = ranked[0]
        person = people_snapshot[best_pid]

        # Distance to the RUNNER-UP. Reported, not gated on: with a
        # single-person gallery there is no runner-up, so making it a
        # requirement would mean the first person enrolled could never be
        # recognised. It is here because a small margin is the signature of a
        # gallery that cannot actually tell two people apart, and that is worth
        # being able to see before a demo rather than during one.
        margin = round(best_score - ranked[1][1], 4) if len(ranked) > 1 else None

        if best_score >= self.announce_t:
            state = "known" if person.approved else "seen"
        else:
            # Below threshold is UNKNOWN, full stop. Not "the closest we have",
            # not a fallback to the only enrolled identity. An unrecognised
            # person must stay unrecognised so the registration dialogue can
            # offer to learn them.
            state, person = "unknown", None

        return {
            "state": state,
            "pid": person.pid if person else None,
            "name": person.name if person else None,
            "score": round(best_score, 4),
            "threshold": self.announce_t,
            "margin": margin,
            "candidates": [
                {"pid": pid, "name": people_snapshot[pid].name, "score": round(sc, 4)}
                for pid, sc in ranked[:5]
            ],
            "probe_norm": round(probe_norm, 4),
        }

    def match(
        self, embedding: np.ndarray
    ) -> tuple[str, Person | None, float]:
        """Pure read-only match. Returns (state, person_or_None, score).

        state is one of:
          "known"   — approved person, score >= announce_t → say their name
          "seen"    — matched an unapproved person (say "you've met them")
          "unknown" — nobody cleared the threshold → offer to enroll

        `score` is the best similarity found EVEN WHEN the state is "unknown",
        so a caller can log how close a rejection was. The person is None in
        that case, which is what stops a near-miss becoming an identity.
        """
        d = self.match_detail(embedding)
        person = self.people[d["pid"]] if d["pid"] else None
        return d["state"], person, d["score"]

    def observe(
        self, embedding: np.ndarray
    ) -> tuple[str, Person | None, float, bool]:
        """Match + update last_seen + maybe add embedding to template.

        Returns (state, person_or_None, score, enrolled_new_embedding).
        enrolled_new_embedding is True when a high-confidence re-sighting
        added a new embedding to an existing template.
        """
        state, person, score = self.match(embedding)
        enrolled = False

        with self._lock:
            now = time.time()
            if person is not None:
                person.last_seen = now
                person.seen_count += 1
                # High-confidence re-sighting: update template (not exceeding MAX_EMB)
                if score >= self.enroll_t and len(person.embeddings) < MAX_EMB:
                    person.embeddings.append(_unit(embedding).tolist())   # FACE-03
                    self._dirty = True
                    enrolled = True
            return state, person, score, enrolled

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def new_pid(self) -> str:
        return str(uuid.uuid4())[:8]

    def all_persons(self) -> list[dict]:
        with self._lock:
            return [
                {
                    "pid": p.pid,
                    "name": p.name,
                    "approved": p.approved,
                    "seen_count": p.seen_count,
                    "last_seen": p.last_seen,
                    "intro_text": p.intro_text,
                }
                for p in self.people.values()
            ]
