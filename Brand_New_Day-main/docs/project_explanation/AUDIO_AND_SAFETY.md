# Audio and safety — why the system throws speech away

Describes what is implemented in `python_engine/speech_arbiter.py`, `speech_composer.py` and
`audio.py`. Not a design sketch — every rule below is in the code and pinned by tests.

---

## 1. Why stale audio is dangerous

Speech is slow. Synthesising and speaking one sentence takes **1–3 seconds**. The camera produces
**25–30 frames per second**. Those two facts do not fit together, and everything in this document
follows from that.

Consider three consecutive frames:

```
frame 100    no hazard          → "Person ahead."          queued, ~2 s to say
frame 101    vehicle appears    → "Vehicle directly ahead." CRITICAL
frame 102    the person is gone
```

A queue that simply plays what it was handed says *"Person ahead"* while the vehicle from frame
101 is the thing about to hit the user. The user acts on a scene that no longer exists.

**A correct warning about a four-second-old world is a wrong warning.** It is not a late warning
that is still a bit useful — it actively directs someone into danger, and it is delivered in the
same confident voice as a true one. That is worse than silence.

And there is a second cost, slower but just as serious: **false alarms teach the user to ignore
the system.** A user who has learned to talk over the assistant will also talk over the warning
that mattered. Every unnecessary utterance spends a little of the only thing this system has.

## 2. The obvious fix is wrong

```python
if speech.frame_id != latest_frame_id:
    discard()
```

This makes the system **mute**. At 30 fps, roughly 60 to 90 new frames arrive while a single
sentence is being spoken, so nothing is ever from the latest frame and everything is discarded.

That is not hypothetical here. An earlier version of the queue dropped items on **age** alone, and
because almost all of an item's age is *the previous utterance being spoken*, every item that
waited its turn was over the threshold when the worker reached it. The user heard **nothing at
all, from either output**. 21 unit tests, `py_compile` and a 598-case suite all passed with the
system silent, because every test asserted on the *drop* behaviour and none asserted that anything
ever comes out the other end.

> **When adding a filter to an output path, test that something still comes out.**

## 3. What is actually implemented: current-state supersession

The rule, in one line:

> An utterance is superseded when **a newer perception cycle exists AND it concluded something
> different.**

Both halves are load-bearing, and each alone fails:

| | consequence |
|---|---|
| newer frame alone | mute — the camera always outruns the speaker |
| changed state alone | nothing ever expires — a stale observation stays valid forever |
| **both** | an observation stays valid while the world still looks the same, **however many frames pass**, and dies the instant it doesn't |

```python
# speech_arbiter.py — Arbiter.superseded(), verbatim
if event.generation <= 0 or self.current_generation <= 0:
    # No provenance on one side or the other: fall back to the per-kind rule
    # rather than guessing. Never discard something we cannot reason about.
    if event.kind == CRITICAL:
        return False
    return self._newest_by_kind.get(event.kind, 0) > event.seq

newer_exists  = self.current_generation > event.generation
world_changed = self.current_state_token != event.state_token
return newer_exists and world_changed
```

**Critical hazards are not exempt.** They used to be, on the reasoning that two hazards are two
dangers. That was wrong in the direction that matters: it meant *"obstacle ahead"* could still be
spoken after newer perception had seen the obstacle gone. A hazard the world no longer contains
is a false alarm, and false alarms are how a user learns to ignore the real one.

`observe_perception(generation, state_token)` is called from the frame path on **every processed
frame, including silent ones**. That matters more than it looks: the case that most needs handling
is an obstacle simply *disappearing*, which generates nothing to say — and without a call on that
frame, the old warning would still look valid.

The `state_token` is the composed sentence. Two frames that produce the same sentence describe the
same world *to the user*, so an earlier utterance is still correct. This is a proxy and is
recorded as one in §8.

```
Camera
  │
  ▼
Perception  ──────────────►  observe_perception(generation, state_token)
  │                                        │  (EVERY frame, speaking or not)
  ▼                                        ▼
speech_composer                     Arbiter's view of "now"
  │                                        │
  ▼                                        │
SpeechEvent  ──── admit() ────►  arbitration
  │  carries: frame_id, capture_ts,        │
  │  generated_ts, kind, generation,       │
  │  state_token, seq                      │
  ▼                                        ▼
queue  ─────── should_speak() checked AGAIN immediately before playback
  │
  ▼
playback → phone
```

The final `should_speak()` check happens **immediately before playback**, not at enqueue time.
That is the whole point: the world may have changed during the wait.

## 4. Four classes of utterance

```python
CRITICAL = 3      # a hazard
INTERACTION = 2   # a conversation the user is part of
NAVIGATION = 1    # routine guidance
INFORMATION = 0   # advisory, e.g. "Rahul is approaching."
```

with different lifetimes:

| kind | expiry | rationale |
|---|---|---|
| CRITICAL | 4.0 s | Worth hearing even slightly late |
| INTERACTION | 8.0 s | A question must survive long enough for a person to answer it |
| NAVIGATION | 2.0 s | Routine guidance about a scene that has moved on is noise |
| INFORMATION | 1.5 s | The least perishable content, but the first thing to drop |

**Preemption rules** (`Arbiter.drop_for`):

- A new NAVIGATION observation supersedes any queued NAVIGATION observation — the single-slot rule
  that stops a backlog forming.
- A CRITICAL hazard clears every queued item **except** CRITICAL and INTERACTION.
- Non-speech control items (a voice-profile change) are **never** dropped. They are not speech, and
  losing one leaves the engine permanently out of sync with what the user asked for.

Two consequences worth stating, because they are choices:

- **An identity announcement is INFORMATION, not INTERACTION.** As INTERACTION it would survive a
  critical hazard's preemption and be spoken *ahead* of a collision warning. No name is worth that.
- **A registration question is INTERACTION, not NAVIGATION.** As NAVIGATION it could be silently
  superseded by the next routine observation while the dialogue moved to `AWAITING_CONFIRM` and
  waited twenty seconds for the answer to a question the user never heard. That was a real defect,
  found while wiring the announcement, and it is now pinned by a test.

## 5. Two genuinely different current hazards are both kept

Deduplication by text similarity would be a mistake: *"Vehicle ahead"* on the left and *"Vehicle
ahead"* on the right are the same words describing two different dangers. Events from the **same
generation** cannot supersede each other, because neither is newer than the other. Both stand.

## 6. Why no numbers are ever spoken

`speech_composer.assert_speakable()` refuses any digit; a violation degrades to `"Stop."` with a
logged error rather than speaking the leak.

This is not a style preference. Monocular depth here is a heuristic from an assumed object height;
it was 15% wrong before the intrinsics fix, and for depth-model obstacles it has **no metric scale
at all**. Saying *"1.2 metres"* states a precision the system does not have, and asks a walking
person to do arithmetic in traffic. A relative-depth obstacle gets no proximity word whatsoever
and is called *"something"* rather than given a name it cannot justify.

One obstacle per utterance, worst threat first. An absent depth sorts as FAR, so an unknown
distance can never promote itself to the most urgent thing in the scene.

## 7. Instrumentation

Every utterance logs its own provenance at the moment of playback:

```
[TTS] Speaking <critical u5 frame=102 seq=41>  frame_age=287ms decision_age=143ms queue_wait=98ms
```

- `frame_age` — how old the camera frame was when the user heard it. **The number that matters.**
- `decision_age` — time since the decision was made
- `queue_wait` — time spent waiting for the speaker

Counters on the arbiter: `dropped_superseded`, `dropped_expired`, `preemptions`, `spoken_current`.

> **NOT MEASURED live.** The fields are carried, computed and logged, and the counters increment,
> but no capture session with speech firing has been run against them. `last_playback_frame_age_ms`
> is `None` until an utterance with capture provenance is spoken — deliberately not 0, which would
> read as perfectly fresh.

## 8. Honest limitations

- **The state token is the spoken sentence.** It works because identical sentences mean identical
  user-relevant worlds, but two genuinely different scenes that happen to compose to the same words
  would be treated as one. A structured token — hazard class plus bearing — would be tighter.
- **Two preemption paths overlap.** `audio.py`'s older `_drop_queued_below` usually fires first on
  urgency alone, so the arbiter's `preemptions` counter under-reports. Harmless, but the counter is
  not a complete census.
- **`test_speech_composer.py` asserts on a source literal** (`generate_speech(spoken_text`) to
  guarantee the composed sentence, not the telemetry line, reaches TTS. It is therefore sensitive
  to reformatting that call. This is a deliberate trade — the assertion catches a real safety
  regression — but it will surprise someone.
- **No live validation of frame age at playback**, as above.

## 9. Tests

| File | Cases | Covers |
|---|---|---|
| `tests/test_speech_arbiter.py` | 21 | Supersession, expiry, priority, backlog |
| `tests/test_current_state_supersession.py` | 14 | The six deterministic scenarios + the anti-muteness guard |
| `tests/test_audio_freshness_integration.py` | 8 | The queue end to end |
| `tests/test_face_announcement.py` | 10 | Utterance classification for identity and dialogue |

The single most important test in the set is
`test_a_steady_world_does_NOT_silence_the_system`: twenty cycles of an unchanged world must leave
the pending utterance **speakable**. Making the system silent would be worse than the bug it was
meant to fix, and that is the failure this whole design walks past.
