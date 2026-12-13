# Face recognition and registration

Status as of **2026-09-02**: implementation complete and fixed; verified end to end through the
real HTTP service with real face images. **Real-device validation with live people is still
pending** — see §7.

---

## 1. The bug this feature spent most of its life with

Reported symptom, in the user's words:

> *"Almost every person is recognized as Ayush."*
> *"An unknown person does NOT trigger the registration conversation."*

Two symptoms, one cause, and it was not in the recognition logic.

`face_recognition_service/embedder.py` returned InsightFace's **raw** embedding, `f.embedding`,
whose L2 norm is about 25. `face_recognition_service/gallery.py` compares with a bare dot product
against `ANNOUNCE_T = 0.6074` — a threshold that is only a cosine similarity **when both vectors
are unit length**. InsightFace exposes both:

```python
f.embedding         # raw, ||v|| ≈ 25
f.normed_embedding  # raw / ||raw||, ||v|| = 1.0
```

Fed raw vectors, the dot product came out at roughly `||a|| · ||b|| · cos ≈ 619 · cos`, so the
**effective cosine threshold became 0.6074 / 619 = 0.00098**. Any face that was not actively
*anti*-correlated with the enrolled one cleared it. The single enrolled identity won every
`argmax`. And because nothing could ever score below the bar, `state="unknown"` was unreachable —
which is why the registration dialogue never fired either.

The stored gallery confirmed it exactly: the one enrolled embedding had **L2 norm 24.8811**, not
1.0.

### Measured, against the real running service

Same service, same gallery, same image — `t1.jpg`, InsightFace's own sample photograph of people
who are definitively not the enrolled person:

| | before | after |
|---|---|---|
| verdict | **known → "Ayush"** | **unknown** |
| score | **83.403** | **0.1286** |
| threshold | 0.6074 | 0.6074 |
| `face_detected` | true | true |

The arithmetic reconciles: `0.1286 × (24.88 × 26.06) = 83.4`.

And `face_detected: true` with `state: unknown` is precisely the condition that starts the
five-second registration dwell — so fixing the scale is also what made registration reachable.

### The fix

1. **`embedder.py`** returns `f.normed_embedding`. The contract is fixed at the only place that
   produces embeddings.
2. **`gallery.py` no longer trusts it.** It L2-normalises on `add()`, on `observe()`, on `load()`
   and on the probe in `match_detail()`. A `gallery.json` written by the old code is still on
   disk, and a stale file must not be able to reintroduce the bug. Normalising preserves
   direction, so repairing an old file **keeps the enrolment** — nobody has to re-register.
3. **The threshold was not touched.** It was never the problem, and changing it would have masked
   the real fault.

## 2. Why it was invisible

The service returned a confident name and a score, and **nothing printed the score next to the
threshold it had been compared against**. One line showing `similarity=83.403 threshold=0.6074`
would have ended the investigation before it started. Every recognition now logs:

```
[FACE_RECOGNITION] probe_norm=1.0
    candidate='Ayush' similarity=0.1286
    best=- score=0.1286 threshold=0.6074 margin=None decision=UNKNOWN
```

`probe_norm` is the number that identifies this class of bug on sight. `margin` is the distance to
the runner-up — **reported, not gated on**: with a single-person gallery there is no runner-up, so
requiring a margin would mean the first person enrolled could never be recognised. It is there
because a small margin is the signature of a gallery that cannot actually tell two people apart,
and that is worth seeing before a demo rather than during one.

## 3. The pipeline

```
camera frame (JPEG, from the phone)
        │
        ▼  POST /recognize  (bearer IPC_SECRET, 500 ms cap, advisory)
┌───────────────────────────────────────────────┐
│ face_recognition_service — :8001, own venv    │
│                                               │
│  SCRFD det_500m.onnx      detect faces        │
│  largest bbox first       (the person being   │
│                            addressed)         │
│  5-point align → 112×112                      │
│  w600k_mbf.onnx (MobileFaceNet) → 512-d       │
│  L2-normalise                    ← THE FIX    │
│        │                                      │
│        ▼                                      │
│  cosine vs stacked gallery matrix             │
│  best score PER PERSON, not per row           │
│        │                                      │
│   ┌────┴─────────────────┐                    │
│   │ score ≥ 0.6074 ?     │                    │
│   └────┬────────────┬────┘                    │
│      yes            no                        │
│        │             │                        │
│  approved?      state="unknown"               │
│   ┌────┴────┐    person=None                  │
│  yes       no                                 │
│   │         │                                 │
│ "known"  "seen"                               │
└───────────────────────────────────────────────┘
```

**Enrolment and recognition share exactly one code path** — both call
`Embedder.embed_one(frame)`. Same detector, same crop, same alignment, same resize, same
normalisation. That is what makes the embedding produced when registering Rahul comparable to the
one produced when Rahul returns, and it is why this could never have been fixed by tuning a
threshold.

## 4. The presence state machine

`python_engine/face_registration.py`. Five seconds of **continuous presence**, not five seconds of
wall clock.

```mermaid
stateDiagram-v2
    [*] --> NO_FACE

    NO_FACE --> TRACKING: face_detected and state != known
    TRACKING --> TRACKING: still present (dwell accumulating)
    TRACKING --> NO_FACE: absent longer than PRESENCE_GRACE_S (1.2 s)
    TRACKING --> ANNOUNCE: state == "known"
    ANNOUNCE --> NO_FACE: 30 s per-person announcement cooldown

    TRACKING --> AWAITING_CONFIRM: unknown, present ≥ 5.0 s
    note right of AWAITING_CONFIRM
        "Someone I don't recognise is nearby.
         Do you want to register them?"
        Spoken as INTERACTION so it cannot
        be superseded while it waits.
    end note

    AWAITING_CONFIRM --> AWAITING_NAME: "yes"
    AWAITING_CONFIRM --> DECLINED: "no" / "cancel" / "not now"
    AWAITING_CONFIRM --> ENROLLING: "yes, this is Priya" (both answers at once)
    AWAITING_CONFIRM --> NO_FACE: 20 s dialogue timeout
    AWAITING_CONFIRM --> AWAITING_CONFIRM: neither yes nor no — ask once more

    AWAITING_NAME --> ENROLLING: a valid name
    AWAITING_NAME --> AWAITING_NAME: name not understood — ask again
    AWAITING_NAME --> DECLINED: "cancel"
    AWAITING_NAME --> NO_FACE: 20 s timeout, NOTHING enrolled

    ENROLLING --> ENROLLED: POST /enroll then POST /approve
    ENROLLED --> NO_FACE: "Registered Rahul."
    DECLINED --> NO_FACE: silent for DECLINE_COOLDOWN_S (300 s)
```

### Why each number is what it is

| Constant | Value | Reason |
|---|---|---|
| `DWELL_SECONDS` | 5.0 | Shorter and it offers to register everyone who walks past. Longer and a genuine introduction is over before it asks |
| `PRESENCE_GRACE_S` | 1.2 | A detector drops a face for a frame or two constantly — a blink, a head turn, motion blur. Restarting the dwell on every gap means the threshold is never reached in real conditions |
| `DIALOGUE_TIMEOUT_S` | 20.0 | A question asked into an empty room must not leave the system treating the user's next unrelated sentence as a person's name |
| `DECLINE_COOLDOWN_S` | 300.0 | So it does not ask about the same colleague every five seconds for an afternoon |
| announcement cooldown | 30.0 | Per person |

**The dwell only runs for a face that is actually there.** That is why the caller passes
`face_detected` separately from `state`: an empty corridor and an unfamiliar person both used to
report `state="unknown"`, and offering to register an empty corridor is the obvious failure of a
naive implementation.

**Nothing is enrolled without an explicit spoken yes AND a name.** A silent auto-enrol would fill
the gallery with strangers from a bus queue. `extract_name` is deliberately conservative: it
strips lead-ins repeatedly and in either order (a single pass gets *"yes this is Priya"* wrong and
enrols a person called *"This Is Priya"*), rejects anything over three words, and rejects words
that are never names. Enrolling the wrong string is worse than asking again — the name is what the
system will say aloud on every future encounter, and a blind user cannot inspect the gallery to
fix it.

## 5. The approval gate, and why the voice path is allowed through it

`POST /enroll` always creates a person with `approved=False`. Until a caregiver approves them, the
system says *"you have met this person before"* and never asserts a name. That closes the
impersonation route: a stranger claiming to be a family member is enrolled as provisional, and the
device never vouches for them.

The spoken registration flow calls `/approve` immediately afterwards. That is a deliberate
departure, and the reasoning is that **the gate is not being removed, it is being satisfied**: the
approval it asks for is a human decision, and on this path a human has just made it out loud. The
user was asked whether to register this person, said yes, and supplied the name themselves.
Requiring them to then find a laptop and approve what they had just dictated would leave the
feature exactly as unusable as it was before — which was the original problem, since the one
person who needed names was the one person who could not add them.

## 6. It cannot block safety

By construction, not by care:

- Runs **after** every safety decision in the frame is committed.
- **Dispatched, never awaited** — `create_task` plus an in-flight guard.
- Rate-limited to once per 2 s; skipped entirely if the frame is already >450 ms old.
- 500 ms hard client timeout; **every** exception returns `None` silently.
- The sidecar is a separate process. If it crashes, `_recognize_face` returns `None` and the
  navigation loop does not notice.
- A registration dialogue waiting for a name blocks nothing — the dwell and the conversation live
  in a pure state machine that performs no I/O.
- A critical hazard **preempts** registration audio through the existing arbiter. No second audio
  system was built.

## 7. What is proven, and what is not

**Proven, end to end, through the real HTTP service on 2026-09-02** (see §1 for the before/after):

- Three distinct strangers from a group photograph → `unknown` at scores −0.0078, 0.1005, −0.1042,
  all far below 0.6074. Under the old code the middle one scored ≈65 and would have been "Ayush".
- Enrol one of them as `TEST_Rahul` → `approved=False` → recognised as **`seen`, not by name**.
- `POST /approve` → same face now returns **`known`, `TEST_Rahul`**.
- A different stranger, same moment, same gallery → still `unknown`. **Not** TEST_Rahul, **not**
  Ayush.
- Gallery listed both identities; the test identity was then deleted and the gallery restored.

**NOT proven — needs a camera and real people:**

- Recognition of the *same person* across pose, lighting and distance. The cycle above re-used the
  identical image, so it scores 1.0 and proves the plumbing, not robustness.
- Whether `ANNOUNCE_T = 0.6074` is the right operating point on this camera. It is documented as
  calibrated at 0.1% FAR on a preliminary five-person set, which is conservative — a real person
  under egocentric conditions may score in the 0.4–0.7 band and be missed. **This is the most
  likely remaining problem, and the diagnostic log now makes it measurable in one session.**
- The five-second dwell against a real moving person.
- The spoken dialogue with real ASR.

### Procedure to close it

With the stack running and the phone streaming, watch `logs/face_recognition.log`:

1. **Person A (enrolled).** Expect `decision=KNOWN` and *"Ayush is approaching."* If the log shows
   `decision=UNKNOWN` with a score in the 0.4–0.6 band, the threshold is too tight for this camera
   — that is a calibration decision to make with the numbers in front of you, not a guess.
2. **Person B (unknown).** Expect `decision=UNKNOWN`, then after ~5 s the spoken offer. Answer
   *"Yes"* → *"What is their name?"* → *"Rahul"* → *"Registered Rahul."*
3. **Person B returns.** Expect `decision=KNOWN`, *"Rahul is approaching."* No second offer.
4. **Person C (unknown).** Expect `decision=UNKNOWN`. **Not** Ayush, **not** Rahul.

## 8. Known limitation: the dwell does not identify *which* unknown face

`note_face()` tracks "an unfamiliar face is present", not "*this particular* unfamiliar face is
present". If person B leaves and person C arrives within the 1.2 s grace window, the dwell carries
over and the offer may be made about C using B's accumulated time.

This is real, and it is documented rather than fixed because fixing it properly needs per-face
tracking identity carried from the sidecar into the dialogue — new machinery, on a path that is
advisory. In practice the 1.2 s window makes it unlikely. The consequence if it happens is a
registration offer made slightly early about the right person, or an offer about the wrong one
that the user answers "no" to.

## 9. Files

| File | Role |
|---|---|
| `face_recognition_service/embedder.py` | InsightFace wrapper. **Where the fix lives** |
| `face_recognition_service/gallery.py` | Matching, thresholds, normalisation, `match_detail()` |
| `face_recognition_service/service.py` | FastAPI :8001, auth, diagnostic logging |
| `face_recognition_service/gallery.json` | Enrolled identities (repaired to unit norm; raw backup kept beside it) |
| `python_engine/face_registration.py` | The dwell + dialogue state machine. No I/O |
| `python_engine/main.py` | `_recognize_face`, `_face_lookup_and_react`, `_enrol_face` |
| `python_engine/tests/test_face_gallery_identity.py` | 17 tests — the scale bug, both directions |
| `python_engine/tests/test_face_registration.py` | 30 tests — the dialogue |
| `python_engine/tests/test_face_announcement.py` | 10 tests — what the user hears |
