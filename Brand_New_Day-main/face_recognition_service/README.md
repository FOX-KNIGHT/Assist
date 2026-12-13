# `face_recognition_service/` — the face-identity sidecar

InsightFace `buffalo_s` plus a caregiver-approval gallery.

**Runs as a separate process on `:8001`, in its own venv — by design, not by accident.**

---

## Why it is isolated

`pyproject.toml` says it in the dependency list itself:

```toml
# Core recognition stack — these versions CONFLICT with python_engine's pinned ABI.
# This is WHY this service MUST run in its own venv/process. Do NOT merge with python_engine.
insightface>=1.0.1
onnxruntime>=1.28.0
numpy>=2.5.2
opencv-python>=5.0.0.93
```

`python_engine` pins `numpy==1.26.4` and `opencv-python==4.10.0.84`, and its `blind_vision` pybind11
extension is compiled against those. Sharing a venv breaks the C++/pybind11 ABI — see
`../../blind app/INTEGRATION.md`. Python 3.13 here, 3.11/3.12 there.

---

## Files

| File | Lines | What it is |
|---|---|---|
| `service.py` | 317 | The FastAPI app. Seven routes, bearer auth, base64 frame decode, `MatchResponse`. |
| `gallery.py` | 304 | `Person`, `Gallery`, the thresholds, cosine matching, template update, JSON persistence. |
| `embedder.py` | 74 | The InsightFace wrapper — SCRFD detection + ArcFace embedding, largest face only. |
| `gallery.json` | — | The persisted gallery. `gallery.json.raw-backup` is a pre-migration copy. |
| `start_service.bat` | — | `uv run uvicorn service:app --port 8001` |
| `pyproject.toml`, `uv.lock` | — | The isolated environment, locked. |

---

## Quick start

```powershell
cd face_recognition_service
uv sync                 # creates .venv with Python 3.13 + insightface + opencv 5
.\start_service.bat     # or: uv run uvicorn service:app --port 8001
```

The first `recognize` call downloads `buffalo_s` (~125 MB) to `~/.insightface/models/`.

Enable it in the engine's `.env`:

```env
FACE_REC_ENABLED=1
FACE_REC_URL=http://localhost:8001
FACE_GALLERY_PATH=...        # optional
```

`Boot-System.bat` then starts it automatically.

---

## API

All routes except `/health` require `Authorization: Bearer <IPC_SECRET>`.

| Endpoint | Purpose |
|---|---|
| `GET /health` | Liveness |
| `POST /recognize` | Match the **largest** face in the frame → `known` / `seen` / `unknown` |
| `POST /enroll` | Add a provisional person (**always `approved=False`**) |
| `POST /approve/{pid}` | Caregiver: allow name announcement |
| `DELETE /persons/{pid}` | Remove a person |
| `GET /gallery` | List everyone |
| `POST /gallery/save` | Persist `gallery.json` |

`main.py` proxies three of these as `/api/face/enroll`, `/api/face/approve/{pid}` and
`/api/face/gallery`.

### Match states

| State | Meaning | What the engine does |
|---|---|---|
| `known` | Approved person, score ≥ `ANNOUNCE_T` | Speak the name + `intro_text` |
| `seen` | Matched, but **not** caregiver-approved | Say *"you have met this person before"* — never the name |
| `unknown` | No match | Silence, optionally offer enrolment |

---

## The four safety invariants

1. **Face recognition is advisory only.** It is never on the TTC / collision-avoidance path.
2. **Enrolment is always provisional.** `approved=False` until a caregiver calls `/approve/{pid}`.
   `service.py:268` carries the invariant as a comment on the literal.
3. **`ENROLL_T > ANNOUNCE_T`** (0.6137 > 0.6074). Writing into a stored template requires *higher*
   confidence than announcing a name, because a bad write is permanent and a bad announcement is
   one sentence.
4. **`"seen"` never reveals a name.**

These are policy, not implementation detail. They are the reason this service is safe to run at all,
and they should be asserted by a test rather than only documented — see the upgrade notes.

---

## Latency

**LATENCY-14.** The engine's face hop used to `await` an HTTP round trip inline, up to a 500 ms
timeout, and did a redundant `imdecode` + `imencode` of a frame it had already decoded — 4.5 ms P50
wasted and a 39 % larger payload, on the frame path.

It is now **dispatched off-path with an in-flight guard**, sending the original JPEG bytes, and the
pipeline reads whatever the last *completed* background lookup produced. Keep it that way: nothing
that can take 500 ms belongs on a path with a 50 ms budget.

---

## Calibration

`ANNOUNCE_T` and `ENROLL_T` in `gallery.py` are **calibrated on a five-person synthetic dataset.**
Recalibrate on real data before any live use:

```bash
# In the original face_recognition_SIH repo (a separate checkout)
uv run collect.py <name> --condition portrait
uv run collect.py <name> --condition egocentric
uv run run_calibration.py data/portrait
uv run run_calibration.py data/egocentric
```

Paste the printed threshold into `gallery.py:ANNOUNCE_T`.

**Egocentric is the condition that matters.** A head-mounted camera on a walking person produces
angles, blur and distances that a portrait set does not represent at all, and a threshold tuned on
portraits will be wrong in the direction that announces the wrong name.

---

## State

**Newly enabled, and the identity-announcement path has not been exercised on a live walk.** The
"everyone is Ayush" failure class (FACE-03/04) was found and fixed, with regression coverage in
`python_engine/tests/test_face_gallery_identity.py`, `test_face_consent.py`,
`test_face_announcement.py` and `test_face_registration.py`.

The consent dialogue lives on the engine side, in `python_engine/face_registration.py`: it asks
before enrolling, waits, parses affirmative / negative / a name, and **auto-pauses when more than
one person is present** (FACE-05).

---

## Upgrade notes

1. **`buffalo_s` → `buffalo_l`** (ArcFace R100) if the GPU has headroom, or **AdaFace**, which is
   built specifically for low-quality and blurred faces — exactly what a walking, head-mounted
   camera produces. `buffalo_s` struggles at egocentric angles and distances, which is this
   application's *normal* condition, not its edge case.
2. **Recalibrate on egocentric data.** See above. This outranks the model swap.
3. **Bind identity to a track id, not a frame.** Require k-of-n agreement across frames of the same
   track before announcing. That kills the wrong-name failure class architecturally, rather than by
   threshold tuning — and it costs nothing, because `gpu_detector` already produces stable track ids.
4. **Add presentation-attack detection** if the gallery ever gates more than a spoken name.
5. **Turn the four invariants into tests.** They are the safety argument for this whole component;
   a comment cannot fail CI.
6. **Consider whether the sidecar can be merged later.** The ABI conflict is real *today* because
   `blind_vision` is compiled against numpy 1.26. If the C++ tier is retired (see the master
   README §5.1 and `../BlindAssistant/README.md`), the reason for a second venv goes with it.
