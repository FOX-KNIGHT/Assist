# Live demonstration script

For each step: **what the judge sees**, **what is happening technically**, **what to say**, and
**what proves it is real**.

> **Rule for the whole demo:** if something fails, say what failed and what it means. This project's
> credibility rests on being the team that measures rather than the team that claims, and a judge
> who watches you narrate a failure honestly will believe your successes.

---

## Before they arrive — 15 minutes

```bash
# 1. Phone plugged in, USB debugging on
adb devices                                    # expect: <serial>  device

# 2. Both forwards (Boot-System.bat does this; verify anyway)
adb forward --list                             # expect tcp:9100 and tcp:9101

# 3. Boot the stack, in order
Boot-System.bat

# 4. Face sidecar
cd face_recognition_service && start_service.bat

# 5. Prove it is up
curl http://127.0.0.1:8001/health
netstat -ano | findstr "8000 8001 9000 5555 5560"
```

Checklist:

- [ ] `logs/rust.log` shows **"TCP Heartbeat listener bound successfully"** — not `IPC_SECRET missing`
- [ ] `logs/julia.log` is non-empty (it JIT-compiles for 60–90 s before binding :5555)
- [ ] Capture **started on the phone** — the app binds :9001 only during a session
- [ ] `logs/python.log` is **not** repeating "produced no frame for 5 s"
- [ ] Carer app open on the second phone, on the same Wi-Fi, pointed at the laptop's LAN IP
- [ ] `DEMO_MODE=false` in `.env` — you want to be able to say this
- [ ] Earpiece in, or phone speaker audible

**Have a spare terminal open on `logs/face_recognition.log`.** It is the best evidence in the demo.

---

## 1. Start the system

**Sees:** five windows coming up in order; the dashboard at `localhost:3000`.

**Technically:** boot order is a hard dependency — Python opens its :9000 connection to Rust during
startup, so Rust must be listening first.

**Say:** *"Five processes in five languages. That's not for show — each boundary stops one thing
stalling another. The phone bridge is separate so a slow vision engine can't back-pressure the
phone's camera. Rust is separate so a Python crash can't take the watchdog with it."*

**Proof:** show `logs/rust.log` binding :9000.

---

## 2. System initialisation

**Sees:** the boot banner naming the vision backend.

**Technically:** the fallback chain is C++ core → CUDA detector → explicitly blind.

**Say:** *"If both vision paths fail it doesn't quietly return zero detections — it announces 'THE
SYSTEM IS BLIND'. A component that's unavailable must say so rather than look healthy."*

---

## 3. Phone connection

**Sees:** frames appearing; `REAL INTRINSICS fx=…` in the log.

**Technically:** the session header carries the camera's true focal length.

**Say:** *"That fx number matters more than it looks. We were using a guessed focal length of 520
where this phone reports 2873 — about 450 at our working resolution. Depth is linear in focal
length, so every distance was 15% too large. A person at 3.14 metres was reported at 3.63. Our
warning threshold is 2.2 metres, so a real 2-metre obstacle read as 2.3 and never entered the
warning path at all. That was the 'it doesn't notice the thing right next to me' complaint,
explained by one number."*

**Proof:** `REAL INTRINSICS` in the log, and `depth_from_real_intrinsics: true` on detections.

---

## 4. Live camera and sensors

**Sees:** live video on the dashboard; telemetry tiles updating.

**Say:** *"Camera, IMU at 200 Hz, GPS, barometer, microphone, device state — eight streams over one
TCP connection with a 13-byte header. And each is stamped with the phone's own capture time, not
the time it arrived. IMU arrives about 1 millisecond old and frames about 100. Fusing them by
arrival order would put the head pose 100 ms ahead of the scene it describes."*

**If asked about the gyroscope, answer honestly:** *"It's verified at 200.3 Hz with zero parse
errors, and it's published as telemetry. Nothing in the navigation path consumes it yet. I'm not
going to claim it does."*

---

## 5. Object detection

**Sees:** labelled boxes, colour-coded by hazard level.

**Say:** *"That's YOLO11s from Ultralytics. We didn't train it and we wouldn't claim to."*

**Then set up the next step:** *"Here's what it can't do. Of 28 common navigation hazards — wall,
door, stairs, kerb, pole, pothole, bollard — exactly zero are COCO classes. It can name a sofa. It
cannot name a kerb. And a kerb is what a white cane is for."*

---

## 6. Depth and tracking

**Sees:** distances on boxes; an unnamed near obstacle flagged with no distance.

**Say:** *"Second model, different question: not 'what is it' but 'is something solid close'. It
gives relative depth, which has no absolute scale — so unless a detection with a trustworthy
distance is in frame to calibrate against, we report no distance at all and call it 'something'. We
don't invent a plausible number."*

**Proof:** show `depth_m: None, depth_is_relative: true` in the telemetry.

### 6b. The trustworthiness demo — do this one

**Do:** point the camera at a small object not in the height table — a toothbrush, a pen, a book.

**Sees:** it is detected, named and drawn, but never escalates to a STOP.

**Say:** *"This is my favourite failure. A toothbrush isn't in our height table, so it got a 1.5
metre catch-all. The system computed it at 11.2 metres. Next frame, five pixels of normal box
jitter, 10.4 metres — that's an implied closing speed of 26 metres per second and a time to
collision of 0.45 seconds. It shouted 'STOP. TOOTHBRUSH AHEAD.' and dispatched an emergency SOS.
Nothing had moved.*

*Every step was arithmetically correct. One input was a guess. So now every distance carries whether
it came from a real measurement or an assumption, and an assumed one is capped — still spoken,
still drawn, but structurally forbidden from triggering an emergency. A system that knows which of
its own numbers to trust is safer than one that's merely accurate on average."*

---

## 7. Current-frame audio — the centrepiece

**Do:** stand in front of the camera so it says something, then **step out of view while it is
speaking**.

**Sees:** the pending warning is dropped. The log names it.

**Say:** *"Speech takes two seconds. The camera runs at thirty frames a second. So while it's saying
'person ahead', sixty new frames have arrived and the person may be gone. Telling a blind person to
step right when the reason has moved isn't a late warning — it's a wrong one, in the same confident
voice.*

*The obvious fix is 'only speak about the newest frame'. We shipped that. **The system went
completely silent**, and 598 tests passed, because every test asked 'did it correctly drop the old
one?' and none asked 'did anything ever come out?'*

*What runs now drops a warning only when a newer frame has seen the world **actually change**."*

**Then immediately:** stand still and let it speak again.

**Say:** *"And that's the other half. A steady world doesn't silence it. There's a test called
`test_a_steady_world_does_NOT_silence_the_system` specifically so nobody reintroduces that."*

---

## 8. Critical hazard priority

**Do:** trigger a near obstacle while routine guidance is queued.

**Sees:** routine speech is cleared; the hazard is spoken first.

**Say:** *"Four classes of utterance with different lifetimes. A hazard clears everything below it.
But a question the user is halfway through answering is not discarded — stranding someone waiting
for a reply is its own failure. And a person's name is classed as the lowest priority on purpose:
if it outranked a hazard it would be spoken ahead of a collision warning, and no name is worth
that."*

---

## 9. Face recognition

**Do:** an enrolled person steps in front of the camera.

**Sees:** *"[Name] is approaching."* — and in `logs/face_recognition.log`:

```
[FACE_RECOGNITION] probe_norm=1.0
    candidate='Ayush' similarity=0.71
    best=Ayush score=0.71 threshold=0.6074 margin=None decision=KNOWN
```

**Say:** *"Every recognition logs its own evidence — the score next to the threshold it was compared
against. That exists because of a bug we only just fixed.*

*Everybody was recognised as the one enrolled person, and no unknown face ever triggered
registration. Two symptoms, one cause, and it wasn't in the matching logic. The face library returns
two vectors — a raw one and a unit-length one — and we were comparing raw vectors against a
threshold that only means anything for unit vectors. That multiplied every score by about 619, so
the effective threshold became 0.001 instead of 0.6. Everything matched. And because nothing could
score below the bar, 'unknown' was unreachable — which is why registration never fired.*

*Measured on the running service: a photo of complete strangers scored 83.4 as the enrolled person.
Same image, same gallery, after the fix: 0.1286, unknown. And we did not touch the threshold —
changing it would have masked the real fault."*

**If it says UNKNOWN for a known person**, do not improvise. Read the score aloud: *"0.52 against a
0.6074 threshold — that's the calibration question I flagged. The threshold was set on a five-person
set at 0.1% false-accept, which is conservative for this camera. Now that the scale bug is fixed
this is a measurement I can take in one session, and I'd rather show you the honest number than a
tuned one."*

---

## 10. Unknown-face registration

**Do:** someone not enrolled stands in view for five seconds.

**Hears:**

> *"Someone I don't recognise is nearby. Do you want to register them for the future?"*
> — "Yes." — *"What is their name?"* — "Rahul." — *"Registered Rahul."*

**Say:** *"Five seconds of continuous presence, with a 1.2-second grace for the blinks and
head-turns every detector drops. Nothing is stored without an explicit spoken yes and a valid
name.*

*This exists because enrolment used to need a laptop and an HTTP client — so the one person who
needed names was the one person who couldn't add them, and everybody stayed 'person' forever."*

**Worth adding:** *"The name parser is deliberately conservative. 'Yes, this is Priya' used to enrol
someone called 'This Is Priya'. That's a name the system would then say out loud forever, and a
blind user can't open the gallery and fix it."*

---

## 11. Future recognition

**Do:** the newly registered person leaves and returns.

**Hears:** *"Rahul is approaching."* — and **no second registration offer.**

**Proof:** `logs/face_recognition.log` shows `decision=KNOWN` with the new name, and a decline
cooldown means the same face isn't asked about again for five minutes.

---

## 12. The carer app receiving real telemetry

**Sees:** live map, fix age, battery, thermal, frame rate.

**Say:** *"The position comes from the blind user's phone, but this app fetches it from the laptop —
the laptop is a mandatory relay. It's LAN-only, and that's a real limitation, not a setting."*

**Then the honesty point, which is the strong one:**

*"Look at the fix — accuracy 100 metres, source 'phone GNSS'. And notice what's missing: bearing and
speed. The phone didn't report them, so we don't send them. A bearing of zero would be a claim of
due north that nothing ever made.*

*This app also used to lie. It said LIVE the moment the socket opened — before a single byte
arrived. And freshness was keyed on 'did any message arrive', which sounds fine until you measure
it: in twelve seconds this socket carries about 628 log messages, 48 audio spectrograms and **six**
telemetry updates. A hundred to one. So the app would show a healthy link for as long as the engine
kept logging, while the carer watched a frozen dot labelled Connected."*

---

## 13. Failure demonstration — the most persuasive part

Do at least two.

### 13a. Kill the face sidecar

```bash
# find the PID on :8001 and stop it
```

**Sees:** navigation continues without a stutter.

**Say:** *"Face recognition is advisory by construction. It runs after every safety decision is
committed, it's dispatched and never awaited, it has a 500-millisecond cap, and every exception
returns None silently. The navigation loop doesn't notice it's gone."*

### 13b. Kill Julia

**Sees:** three timeouts, then the circuit breaker opens; guidance continues.

**Say:** *"A dead Julia used to cost the full timeout on every single frame forever, because a
timeout is indistinguishable from slowness until you've spent the budget. Three strikes, five
second cooldown, one probe on expiry. And navigation carries on with distance and closing speed."*

### 13c. Stop the backend, then restart it

**Sees:** carer app → **DISCONNECTED**, last position retained but dimmed. On restart →
**CONNECTING**, then **LIVE** only once telemetry actually arrives.

**Say:** *"Four honest states: disconnected, no data, stale, live. 'No data' means the socket is up
and the engine has sent nothing — a genuinely different fault from a dead socket, and one the carer
should be able to tell apart. And the last known position stays on the map, dimmed, because
last-known-position is exactly what you need when a link drops."*

> Do 13c **last** — it takes ~60 s to bring the stack back (Julia JIT-compiles before binding).

---

## 14. Measured latency

```bash
python_engine\.venv\Scripts\python.exe tools\latency_benchmark.py ^
    --compare tools\latency_baseline_v2.json --runs 3
```

**Sees:** a per-stage table and **"No regression detected."**

**Say:** *"P50, P95 and P99 — never averages. A mean hides exactly the tail that misses hazards. It
exits non-zero on a regression, so it's a gate, not a report.*

*And it tells you what it doesn't measure: queueing, thread contention, IPC, frame age. That gap
isn't academic — isolated perception measured 29.5 milliseconds while the same work in the pipeline
reported a median of 248. Both were true. The difference was contention, and only having both
numbers made it findable."*

**If asked "is it real-time?"** — *"The frame path is 28.7 milliseconds. The end-to-end sub-50
target is **not met and can't be met laptop-side** — glass-to-glass is about 105 milliseconds,
dominated by capture and transport. That's written down in our latency budget document rather than
quietly dropped."*

---

## Closing, 30 seconds

> *"We didn't train the AI models — YOLO, Depth Anything and InsightFace are public and
> pre-trained, and we say so. What we built is everything between them and the user: what to
> trust, what matters, how danger changes over time, what the user should hear, and what happens
> when a piece breaks.*
>
> *A detector gives you a box and a label. It doesn't tell you whether the distance you computed is
> believable, whether the sentence you composed two seconds ago is still true, or whether saying it
> now would walk someone into traffic. Those are the questions we answer.*
>
> *And everything I've shown you is measured. Where we haven't proven something, our documentation
> says so — including the parts that aren't finished."*

---

## If something breaks mid-demo

| Symptom | Likely cause | Say |
|---|---|---|
| No frames | Capture not started on the phone | *"The app binds its ports only during a capture session — let me start it."* |
| `[Julia: timeout]` | Julia still JIT-compiling | *"It compiles for about 90 seconds before binding. Meanwhile you can watch the circuit breaker do its job."* |
| Carer app blank | Wrong LAN IP, or not on the same Wi-Fi | *"LAN-only — that's the architectural limitation I mentioned."* |
| Everyone is UNKNOWN | Threshold too tight for this camera | Read the actual scores from the log. **Do not tune live** |
| Dashboard blank | Vite fell back to :3001; CORS allows 3000 only | *"Known launcher issue, it's in our defect register."* |
| No audio on the phone | Capture session not running, or a stale APK | Check `adb logcat -s AudioPlaybackServer:V` |

**Never** disable a safety check to make a demo work. If a hazard doesn't fire, explain why using
the log — that is a better demonstration than the one you planned.
