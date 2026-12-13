# Judge Q&A

Answers grounded in the actual implementation. Where something is unverified it says so — a judge
who catches one overclaim will discount everything else you said.

---

## Originality

### What is unique about your project?

The **audio safety arbiter**. Every assistive-vision project detects objects; almost none think
about the two seconds between deciding to speak and finishing the sentence.

Speech takes 1–3 seconds. The camera runs at 25–30 fps. So by the time a warning is spoken, sixty
newer frames exist and the world may have changed. We treat an out-of-date warning as a **wrong**
warning, not a late one — because it directs a blind person confidently into something that is no
longer where it was.

The naive fix (only speak about the newest frame) makes the system mute. **We shipped that bug**,
and 598 tests passed with the system silent, because every test asserted the drop behaviour and
none asserted that anything ever comes out. What runs now supersedes a warning only when a newer
frame has seen the world *actually change*.

Second: **every distance carries whether it can be trusted**, and an untrustworthy one is
structurally forbidden from triggering an emergency. See the toothbrush story below.

### Did you train the AI models?

**No.** YOLO11s is Ultralytics'. Depth Anything V2 is the Depth-Anything team's. Face recognition
is InsightFace buffalo_s. Mistral and LLaVA are Mistral AI's and the LLaVA team's. We did not
train, fine-tune or distil any of them.

### If you didn't train them, what exactly did you build?

Everything between the models and the user:

- Tracking, closing speed, time-to-collision, threat evaluation
- Depth **validity** — knowing which distances came from real camera intrinsics
- Safety arbitration and current-state supersession
- Speech composition with a no-numbers guarantee
- The phone transport, wire protocol and clock-domain correction
- The face gallery, thresholds, approval gate and spoken registration workflow
- The governance/watchdog tier and every fault-handling path
- The measurement tooling that lets us prove all of the above

A detector gives you a box and a label. It does not tell you whether that object is dangerous,
whether the danger is increasing, whether your distance estimate is believable, whether the user
needs telling, what words to use, or whether the sentence you composed two seconds ago is still
true. Those are the questions we answer.

### Why did you use multiple models?

Because they answer different questions and neither can answer the other's.

**YOLO names things it was trained on. Depth Anything measures nearness without needing a name.**
That second one is not redundancy — of 28 common navigation hazards (wall, door, stairs, step,
kerb, pole, lamppost, pothole, bollard, drop-off …), **exactly zero are COCO classes.** YOLO can
name a sofa and cannot name a kerb. A blind person needs the kerb.

### Why YOLO?

Fast, accurate enough, runs on ONNX Runtime with CUDA on modest hardware (11.87 ms P50 measured on
an RTX 3050), and has an ONNX export path that works. It is the pragmatic choice, not a research
claim.

One trap worth mentioning if asked: the ONNX must be exported at **416**, not 640. YOLO11's
attention block bakes a fixed reshape for the export resolution, so a 640-export throws on the
first frame — *after* printing "Successfully loaded" — and the engine silently drops to a much
weaker fallback for the rest of the session.

### Why Depth Anything?

Because of the COCO gap above. It gives a dense depth map for the whole frame, so a doorframe, a
pole or an unlabelled obstacle registers as "something solid is close" even though nothing can name
it.

---

## Distance and reliability

### How do you know distance is reliable?

Honestly: **often we don't, and the system says so.**

Per-object distance is `assumed_real_height × focal_length ÷ box_height_px`. That needs two things
to be true: the object's real height must be known, and the focal length must be the camera's real
one.

- **Real focal length**: taken from the phone's own session header. Using a guessed one made every
  distance ~15% too large — measured, a person at 3.14 m reported at 3.63 m. That is the dangerous
  direction, because the warning threshold is 2.2 m, so a real 2.0 m obstacle read as 2.3 m and
  never entered the warning path at all.
- **Known height**: only for objects in our table. Everything else falls back to a 1.5 m catch-all,
  and **that is the failure mode we guard against**, not one we claim to have solved.

Every detection carries `depth_from_real_intrinsics`, and the threat evaluator takes
`depth_is_trustworthy`.

### What happens if depth is unreliable?

Three graded responses, none of which is "guess anyway":

1. **Assumed object height** → the hazard is capped at MEDIUM. Still spoken, still drawn, still on
   the carer's map — but it **cannot trigger a STOP or an SOS.**
2. **Depth-model obstacle with no metric scale** → reported as `depth_m: None,
   depth_is_relative: True`, described aloud as *"something"* with **no proximity word at all.**
3. **No camera intrinsics** → `source: "unavailable"` is refused outright.

**The toothbrush incident**, because it is the best answer to this question. A toothbrush isn't in
the height table, so it got the 1.5 m catch-all and was computed at 11.2 m. Five pixels of normal
box jitter on the next frame moved it to 10.4 m — implying −26 m/s closing and a TTC of 0.45 s. The
system announced **"STOP. TOOTHBRUSH AHEAD."**, collapsed its own confidence, and the governance
tier dispatched an emergency SOS. Nothing had moved. Every step was arithmetically correct; one
input was a guess. That is where the trustworthiness cap came from.

### How do you prevent false warnings?

Layered, because no single gate is enough:

- Untrustworthy depth cannot escalate to critical.
- Routine guidance waits `ROUTINE_MIN_GAP_S` (6 s) regardless of whether the text changed — box
  jitter used to make the sentence flicker, and every flicker read as new information. That is
  estimator noise being narrated.
- "Everything is fine" is said **once**, not re-confirmed every 8 seconds. A reconfirmation exists
  so a *persisting hazard* isn't forgotten; that reasoning doesn't apply to "all clear".
- Detections must be confirmed across frames before they count.
- A drift monitor vetoes detections that appear to teleport.
- Speech is skipped entirely for frames older than 600 ms.

The reason for all of it: **an assistant that talks constantly trains the user to tune it out**,
and a user who has tuned it out will also miss the one warning that mattered.

### How do you handle stale audio?

An utterance is discarded only when a **newer perception cycle exists AND it concluded something
different**. Both halves matter: newer-frame alone makes the system mute; changed-state alone means
nothing ever expires.

The check runs **immediately before playback**, not when the sentence was queued — because
everything that makes an utterance stale happens while it waits. A critical hazard clears queued
routine speech out of its way. Two different hazards from the same frame both stand, because
neither is newer than the other. Full detail in `AUDIO_AND_SAFETY.md`.

---

## Failure

### What happens if the laptop is slow?

- Frames are drained to the **newest** — the pipeline never works through a backlog.
- Guidance is not spoken about frames older than 600 ms (~a metre of walking), except at the
  highest urgency, where a stale HALT is still worth hearing.
- Every optional stage (face recognition, scene memory, the LLM consensus vote, the explanation
  generator) is rate-limited, in-flight-guarded, and on its own thread pool — **never** the
  detector's.
- Latency warnings name the frame and the backend: `[frame #812 age=97ms backend=gpu-cuda]`. A
  large `age` next to a small `total` means the pipeline is *behind*, not *slow* — different fault,
  different fix.

We learned this the hard way three times: a blocking consensus vote, then the same vote competing
for CPU once made asynchronous, then a full LLM generation dispatched **per frame** at 25 fps,
which inflated perception from ~20 ms to **6,629 ms** and pushed frame age to **75 seconds**.

### What happens if the network disconnects?

- **Phone unplugged**: the orchestrator logs "no frame for 5 s" every 5 s. No frames means no
  guidance — it does not invent any.
- **Carer's app loses the laptop**: the app shows **DISCONNECTED** and retries with capped
  exponential backoff (1 s → 15 s). The last known position stays on the map, dimmed, because
  last-known-position is exactly what a carer needs when a link drops.
- **Socket open but no telemetry**: **STALE**, never LIVE. See below.

### What happens if face recognition fails?

Nothing happens to safety. The sidecar is a separate process; the call is dispatched and never
awaited, has a 500 ms hard cap, and **every** exception returns `None` silently. If it crashes, the
navigation loop does not notice. A registration dialogue waiting for a name blocks nothing — it is a
pure state machine that performs no I/O. And a critical hazard preempts registration audio through
the existing arbiter; we did not build a second audio system.

### How does face registration work?

An unfamiliar face must stay in view for **5 seconds of continuous presence** (with a 1.2 s grace
for the blinks and head-turns every detector drops). Then:

> *"Someone I don't recognise is nearby. Do you want to register them for the future?"*
> — "Yes." — *"What is their name?"* — "Rahul." — *"Registered Rahul."*

Nothing is stored without an explicit spoken yes **and** a valid name. "No" is remembered for five
minutes. A 20-second timeout means a question asked into an empty room doesn't leave the system
treating the user's next unrelated sentence as a person's name.

Name extraction is deliberately conservative — it rejects anything over three words and strips
lead-ins repeatedly, because a single pass turns *"yes this is Priya"* into a person called *"This
Is Priya"*. Enrolling the wrong string is worse than asking again: it's what the system will say
aloud forever, and a blind user cannot inspect the gallery to fix it.

**Be ready for this follow-up: "you said face recognition was broken."** It was, and the fix is the
best story here. Every person was recognised as the one enrolled identity. The cause was not the
matching logic — the embedding library returns two vectors, a raw one and a unit-length one, and we
were comparing raw vectors against a threshold that only means anything for unit vectors. That
multiplied every score by about 619, so the effective threshold became 0.001 instead of 0.6074, and
everything matched. Measured on the running service: a photo of strangers scored **83.4** as the
enrolled person; after the fix the same image, same gallery, scores **0.1286** and returns unknown.
That also fixed the second symptom, because "unknown" had been unreachable — which is why the
registration conversation never fired.

### Why 5 seconds?

Shorter and it offers to register everyone who walks past on a busy street. Longer and a genuine
introduction is over before it asks. It is also a deliberate distinction in our timing policy:
**interaction timing may be slow; safety-response timing may not.** A hazard warning is never
debounced or delayed — a five-second dwell would be indefensible there.

---

## Architecture

### Why not hardware?

Cost and access. A guide dog costs a great deal and takes up to two years to train. Dedicated
assistive hardware is expensive and unavailable in most of the world. A phone is something people
already own. Building on hardware people have is the difference between a product and a prototype.

### Why is the phone not doing the AI?

Three measured reasons: a phone GPU runs these models several times slower (and slower means
staler, which is the entire problem this project is about); sustained AI load makes the phone
**thermally throttle** — measured, throttling status flipped at 7.7 minutes with the AP at 51.5 °C
— which is exactly when you least want it slowing down; and the battery would not survive a walk.

So the phone does what phones are genuinely excellent at: capturing sensors accurately and stamping
them with precise timestamps.

**This is a real limitation, not a design victory.** Today the system needs a laptop nearby. The
honest framing is that this proves the reasoning layer, and making it wearable is the next
engineering problem.

### Why are there two apps?

Two different people with two different jobs.

The **blind app** is worn and has almost no interface, because its user cannot see one — it
captures sensors and plays audio. The **carer app** is for a sighted family member and is a map
plus health indicators. It is deliberately **read-only**: it sends no commands, so a mistaken or
compromised carer session cannot steer the person it is watching.

### How does the Admin app get its data?

`phone GNSS → USB (adb forward) → bridge → orchestrator → /ws/telemetry → app over LAN`.

The position **originates on the assisted person's phone** but the app fetches it from the
**laptop**. The laptop is a mandatory relay. If it is off, or the phone is unplugged from it, or
the carer is not on the same network, there is no location — however healthy the phone is. A carer
in another building needs a relay server, accounts and TLS: a different architecture, not a setting.

### Is the Admin app showing real data?

**Yes, and we can demonstrate it two ways.**

Sampled from the live socket on 2026-09-02, one real payload carried `fix_type: "phone GNSS"`,
`accuracy_m: 100.0`, real coordinates — and, importantly, **`bearing_deg` and `speed_mps` were
absent**, because the engine drops components the phone did not report rather than defaulting them
to zero. A bearing of `0.0` would be a claim of due north that nothing ever made.

The `MOCK_DATA_AUDIT.md` in this folder classifies every occurrence of mock/demo/fake in the
repository. The blind app's Kotlin and Flutter sources contain **zero**. The carer app's Dart
sources contain **zero**. `Boot-System.bat` starts **no** mock process — verified by grep.

### What happens if there is no backend?

The app shows an honest state, never a fabricated one. Four distinct states, derived from what
actually arrived:

| state | meaning |
|---|---|
| `down` | No socket |
| `noData` | Socket up, not one telemetry message has ever arrived |
| `stale` | Telemetry arrived once, but not in the last 8 s |
| `live` | Telemetry arrived recently |

**Two of these are fixes for bugs we shipped.** The app used to publish LIVE the moment the socket
opened — announcing a healthy link before a single byte arrived, and continuing to announce it
against a backend that accepted the connection and then sent nothing. And freshness was keyed on
"did any message arrive", which was badly wrong: measured live, twelve seconds carried **628**
`system_log`, **48** `audio_spectrogram` and **6** `telemetry`. The carer would have seen a frozen
dot labelled *Connected* for as long as the engine kept logging.

Fix age is also computed from when the **coordinates changed**, not when a packet arrived — the
heartbeat republishes the last known fix every 2 s regardless.

### How do you measure latency?

`tools/latency_benchmark.py` reports **P50/P95/P99**, never averages — a mean hides exactly the
tail that misses hazards. It fails the build at >15% and >0.5 ms regression on P50, and takes a
median of three runs because we once chased a phantom 2 ms regression that was pure run-to-run
noise.

Current, measured 2026-09-02 on an RTX 3050 with a real 20 KB phone frame:

| stage | P50 | P95 | P99 |
|---|---|---|---|
| jpeg_decode | 1.79 | 2.12 | 3.09 |
| detection_yolo | 11.87 | 15.85 | 16.12 |
| depth | 12.79 | 19.47 | 21.66 |
| **process_frame_total** | **28.69** | **42.31** | **44.40** |

**What it does not measure**, and we do not quote it as if it did: queueing, thread-pool contention,
IPC round trips and frame age. Those need the full system with a phone attached — and the gap is
not academic. Isolated perception measured 29.5 ms while the same work in-pipeline reported a
median of **248 ms**. Both numbers were true; the difference was contention, and only having both
made it findable.

**If asked whether you hit real-time**: the frame path is 28.69 ms. The **end-to-end** <50 ms
target is **not met and cannot be met laptop-side** — glass-to-glass is ~105 ms, dominated by
capture and transport. This is written down in `docs/LATENCY_BUDGET.md` rather than quietly
dropped.

### What does Rust do?

It is the watchdog, and it is a separate language and process **on purpose**: its job is to survive
the thing it is watching.

It binds TCP :9000, requires authentication, parses a heartbeat, and replies with one of
`OK | VETO_HALLUCINATION | THROTTLE | PRIVACY_LOCKDOWN | SOS_DISPATCH`. A **separate** 5-second
poll loop independently drives SOS dispatch below 0.30 confidence, energy management and the black
box — so the reply path and the poll path can both fire for the same condition.

It trusts nothing. It refuses to start without a real `IPC_SECRET`, and it refuses to file a civic
report for a detected hazard when there is no GPS fix, rather than attaching a fabricated location.

Two of its features honestly label themselves as not-yet-real **in their own log output**: the BLE
braille display (`[Rust-BLE][MOCK]`) and the multi-camera vote, which prints
`(single-camera placeholder — not an independent multi-camera vote yet)`.

### What happens if Python crashes?

Rust stops receiving heartbeats and its independent poll loop keeps running — that is what a
watchdog on a separate process is for. The carer's app shows DISCONNECTED and retries. The phone
stops receiving audio; it does not invent any.

**Honest limitation:** the recovery path is "the watchdog notices and the carer is told". There is
no automatic restart-and-resume of the orchestrator, and we should not claim one.

**Worth telling if you have time:** we once discovered that Rust had *never started on any boot* —
the launcher didn't put `.env` into the environment, so Rust's own guard fired every time and exited.
The whole safety-governance tier was structurally absent while the other four processes came up
healthy and the dashboard reported a running system. Every test suite in the repo was green
throughout. **A green test run says nothing about whether the system boots**, and it took reading
the boot logs to find it.

### What happens if an AI model gives a wrong answer?

Several independent checks, because one is never enough:

- A temporal consistency monitor vetoes detections that teleport between frames.
- Detections must persist across frames before they are confirmed.
- Untrustworthy depth cannot escalate to critical.
- A consensus agent votes on consequential actions, and a rejection is **sticky** for that action.
- The governance tier can return `VETO_HALLUCINATION` on low confidence.
- A depth-model obstacle with no metric scale is called *"something"*, never given a name.

None of this makes wrong answers impossible. It makes a *single* wrong answer insufficient to
produce an emergency.

### What happens during multiple hazards?

**One obstacle per utterance, worst threat first.** Listing three is how a warning becomes noise
the user talks over, and by the time the third is spoken the first has moved.

An absent distance sorts as **far away**, not as zero — so an unknown distance can never promote
itself to the most urgent thing in the scene.

Two genuinely different hazards seen in the *same* frame both stand: neither is newer than the
other, so neither supersedes the other. We deliberately do **not** deduplicate by text similarity —
*"vehicle ahead"* on the left and *"vehicle ahead"* on the right are the same words describing two
different dangers.

### How does your system prioritize safety?

Four utterance classes with different lifetimes and rights:

```
CRITICAL (3)     a hazard                        4.0 s
INTERACTION (2)  a conversation the user is in   8.0 s
NAVIGATION (1)   routine guidance                2.0 s
INFORMATION (0)  advisory, e.g. a person's name  1.5 s
```

A critical hazard clears everything queued below it. A question the user is mid-way through
answering is **not** discarded — stranding someone waiting for a reply is its own failure. And a
person's name is INFORMATION *specifically so that a hazard outranks it*: if it were classed as
INTERACTION it would be spoken ahead of a collision warning, and no name is worth that.

Underneath all of it: **the frame path is sacred.** No LLM inference, no disk I/O, no network
request, no model re-initialisation ever sits on it. Optional work is dispatched, rate-limited,
cached or shed — never awaited.

---

## Questions we would rather be asked than caught on

| Question | Answer |
|---|---|
| "Does the gyroscope help navigation?" | **No.** Verified at 200.3 Hz with 0 parse errors, and published as telemetry. Nothing in the navigation path consumes it. It is decoded and discarded |
| "Is everything tested on a real device?" | No. See `VERIFICATION_TABLE.md`, which separates implementation, tests and real-device columns and leaves several real-device cells honestly blank |
| "Has face recognition been validated with real people?" | **Not yet.** The fix is proven end to end through the real service with real photographs, including a full enrol-approve-recognise cycle. Validation with live people in front of the camera is pending, and the exact procedure is written down |
| "Is the C++ vision core used?" | It exists and works, but the live system runs the GPU path — the C++ MOG2 foveation collapses to 1.4–5.8 fps on a handheld camera. Both are in the repo |
| "Any known broken tests?" | One: a hand-edited indoor map has an unroutable `hostel_room` node. It is a data error in a fixture, it is not hidden, and it has been failing openly rather than being deleted |
| "What is the single biggest weakness?" | It needs a laptop. Everything else is engineering; that one is architectural |
