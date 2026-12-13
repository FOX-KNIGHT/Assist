# The pitch: what makes this different, and what we would train next

Written to be read out loud. Part 1 is the pitch in plain words. Part 2 is the honest answer to
*"but you didn't train anything"* — including a real plan for the model that is genuinely worth
training. Part 3 is the questions you will actually be asked.

> Every number in this document was measured on this machine. Nothing is projected or rounded up.
> Where something is not yet proven, it says so.

---

# PART 1 — THE PITCH

## The one sentence

> **Anyone can detect an obstacle. The hard part is deciding whether to say anything, what to say,
> and whether the thing you were about to say is still true two seconds later. That is what we
> built.**

## The problem, in a way anyone gets

A white cane gives you about **one step** of warning, at ground level, only where you sweep it. It
cannot tell you the thing ahead is a parked scooter rather than a wall, that a car is turning in,
or that the person approaching is your neighbour.

A guide dog solves far more — and costs a fortune, takes up to two years to train, and cannot be
manufactured at scale.

Between *"my cane just hit something"* and *"I can see the street"*, there is nothing.

## The insight the whole system is built on

> **Old information, delivered confidently, is worse than no information.**

Here is why, with two numbers anyone can hold in their head:

- The camera takes about **30 pictures a second**.
- Saying one sentence out loud takes about **2 seconds**.

So while the assistant is saying *"person ahead"*, roughly **sixty newer pictures** have arrived.
The person may have gone. A car may have appeared.

That is not "a bit late". If you tell a blind person to step right and the reason has moved, **you
have just walked them into something** — in the same calm, confident voice you use when you are
right.

Almost every project in this space ignores those two seconds. Ours is designed around them.

## The five things that are genuinely ours

### 1. Speech that expires

We throw a sentence away only when **both** are true: a newer frame exists **and** it saw
something different. So a warning about a chair that is still there stays valid across sixty
frames — but the moment the path clears, the pending warning dies.

**The story that sells this:** we tried the obvious version first — *"only say things about the
newest frame"* — and **the system went completely silent**. Of course it did: by the time any
sentence is ready, sixty newer frames exist. And it didn't show up, because all **598** of our
tests asked *"did it correctly discard the old one?"* and none asked *"did anything ever come
out?"*

A silent safety system is worse than the bug it was meant to fix. There is now a test called
`test_a_steady_world_does_NOT_silence_the_system` whose only job is to stop anyone doing that
again.

### 2. Every distance knows whether it can be trusted

We work out distance the way you do: *"I know roughly how tall a person is, so from how tall they
look I can tell how far away they are."* That only works for objects whose size you know.

**The toothbrush story.** A toothbrush isn't in our height table, so it got a 1.5 m catch-all. The
system computed it at **11.2 m**. Next frame, five pixels of ordinary box jitter — **10.4 m**. Do
the arithmetic: that's an object closing at **26 m/s**, hitting you in **0.45 seconds**. It
shouted **"STOP. TOOTHBRUSH AHEAD."** and fired an emergency SOS to the carer.

Nothing had moved. Every step was arithmetically correct. One input was a guess.

So now every distance carries whether it came from a measurement or an assumption, and an assumed
one is **structurally forbidden** from triggering an emergency. It is still spoken, still drawn —
it just cannot raise the alarm.

> *A system that knows which of its own numbers to trust is safer than one that is merely accurate
> on average.*

### 3. It can see things it cannot name

The object detector knows 80 things. We checked all 80 against a list of 28 ordinary navigation
hazards — wall, door, stairs, step, kerb, pole, lamppost, pothole, bollard, drop-off…

**Zero of them are in the list.**

It can name a sofa. It cannot name a kerb. And a kerb is what a white cane is *for*.

So a second model answers a different question — not *"what is it"* but *"is something solid close
in front of me"* — and when it has no way to know the distance, it says **"something"** with no
distance at all, rather than inventing a plausible number.

### 4. It respects "no"

An unfamiliar person stays in view for five seconds, and the assistant offers to remember them.
Say **no**, and it stops asking — for that person, for that encounter.

It used to ask again every 25 seconds, forever. We measured it: prompts at **t = 5.0, 30.5, 56.0,
81.5, 107.0, 132.5 s**, at somebody simply standing there. Three separate faults behind it,
including one where the dialogue could get stuck and **nobody could ever be registered again for
the rest of the session**.

And when two people are in shot, automatic prompting **pauses** — because "a face is present" is
not "*which* face", and asking an unanswerable question is worse than not asking.

### 5. Remote help that cannot override local safety

A carer can send **turn left / forward / stop** from their phone. But the operator is looking at a
feed that is at best a tenth of a second old, over Wi-Fi, and cannot see what the depth model sees
on *this* frame.

So the operator makes a **request**, and the device decides. Send "move forward" into an obstacle
and the user hears **"Stop."** instead, and the operator is told they were overridden.

There is deliberately **no force button** and **no free-text box**. A test asserts both absences —
because the absence of a feature is exactly what a later "helpful" change puts back.

## What it costs, measured

| stage | P50 | P95 | P99 |
|---|---|---|---|
| decode | 1.60 ms | 2.20 | 2.24 |
| object detection | 11.92 ms | 17.62 | 18.60 |
| depth | 13.06 ms | 19.99 | 21.26 |
| **whole frame** | **28.89 ms** | **39.21** | **39.22** |

Live on a phone: **26–29 fps**, frame age **90–98 ms**. On an RTX 3050 laptop GPU.

We report P50/P95/P99, never averages — a mean hides exactly the tail that misses hazards.

**And the honest caveat we volunteer before anyone asks:** the *end-to-end* sub-50 ms target is
**not met and cannot be met** with a laptop in the loop. Glass-to-glass is about 105 ms, dominated
by capture and transport. It is written down in our latency budget rather than quietly dropped.

## The models we use, and who made them

**We trained none of these. We say so first, every time.**

| Model | By | Size on disk | What it does here |
|---|---|---|---|
| YOLO11s | Ultralytics | 37.9 MB | Names objects (80 classes) |
| Depth Anything V2 Small | Depth-Anything team | 99.1 MB | Nearness for things it cannot name |
| InsightFace buffalo_s | deepinsight | ~166 MB | Face detection + 512-d embedding |
| Mistral-7B-Instruct | Mistral AI | 4.37 GB | Consensus vote on consequential actions |
| LLaVA (+ mmproj) | LLaVA team | 4.08 + 0.62 GB | Scene description on request |
| pyttsx3 / SAPI5, gTTS | Python / Microsoft / Google | — | Speech |

> *"The models are not ours, and we would not claim them. What we built is everything between them
> and the user: what to trust, what matters, how danger changes over time, what the user should
> hear, and what happens when a piece breaks. A detector gives you a box and a label. It does not
> tell you whether that object is dangerous, whether your distance estimate is believable, or
> whether the sentence you composed two seconds ago is still true."*

## Why the architecture looks the way it does

Five languages, eight processes. Not for show — **each boundary stops one thing stalling
another**:

- The phone bridge is a **separate process** so a slow vision engine cannot back-pressure the
  phone's camera.
- The watchdog is **Rust** so a Python crash cannot take it down too.
- Face recognition is a **separate service** because its dependencies conflict with the main
  engine's.

## The demo that lands hardest

Do the **failures**, not the successes. Anyone can show a system working.

1. **Kill face recognition** mid-demo → navigation doesn't blink.
2. **Point at a toothbrush** → it's named and drawn, and cannot trigger a STOP.
3. **Walk an obstacle out of view mid-sentence** → the warning is dropped. Then stand still → it
   still speaks, proving it isn't mute.
4. **Stop the backend** → the carer's app says **DISCONNECTED**, not a frozen dot labelled
   *Connected*.

---

# PART 2 — "SO YOU DIDN'T TRAIN ANYTHING?"

## The short answer

> *"Correct — and using a public model was the engineering decision, not a shortcut. YOLO11s was
> trained on millions of images with compute we do not have. Training a worse detector from
> scratch to be able to say we trained it would make the product worse and the claim no more
> impressive.*
>
> *But there is one model genuinely worth training, and we know exactly what it is, because we
> measured the gap."*

## The gap we actually found

Of **28 common navigation hazards**, **zero** are in the detector's 80 classes:

```
wall  door  doorway  stairs  step  kerb  pole  lamppost  signpost  pothole
branch  overhang  glass door  ledge  drop-off  gate  fence  escalator
handrail  puddle  barrier  bollard  ...
```

**This is the strongest possible answer to the training question**, because it is not defensive —
it names a real limitation, explains why no amount of tuning fixes it, and proposes the specific
model that would.

## What we would train, in priority order

### Priority 1 — A navigation-hazard detector (the one that matters)

| | |
|---|---|
| **What** | Fine-tune YOLO11s onto ~20 navigation-hazard classes COCO lacks |
| **Why this and not from scratch** | Transfer learning keeps the millions of images of general visual features already in the backbone. From scratch on 10k images would be **worse**, and cost far more |
| **Data** | 8,000–15,000 labelled images. Kerbs, stairs, poles, bollards, doors, drop-offs, in Indian street and campus conditions — which is genuinely under-represented in Western datasets |
| **Where from** | Our own capture rig (the phone app already records `.bin` walks), plus Mapillary and open street-level imagery under permissive licences |
| **Labelling** | ~120–200 hours. Bounding boxes only — no segmentation needed for our pipeline |
| **Compute** | The RTX 3050 6 GB we already have. YOLO11s at 416×416, batch 16, ~150 epochs ≈ **18–30 hours**. A rented A100 does it in 2–3 |
| **Timeline** | 6–8 weeks, dominated by collection and labelling, not training |
| **Success criterion** | mAP@0.5 ≥ 0.55 on a held-out set **captured on a different day, in a different location** — because same-day splits flatter you |
| **Cost** | Effectively the GPU we own, plus labelling time. Under ₹40k if labelling is outsourced |

**Why this is defensible:** it is the one place where a bespoke model beats a public one, because
no public model has these classes. Everything else in the stack, a public model does better.

### Priority 2 — An on-device wake-word model

Today the wake word runs **after** cloud speech recognition, which means audio leaves the device
before we know whether we were addressed. A small dedicated model fixes that.

| | |
|---|---|
| **What** | A ~50 k-parameter keyword-spotting CNN for "Hey Assistant" |
| **Data** | ~500 recordings of the phrase + ~5,000 negatives. Augmented with room noise, traffic, and multiple speakers |
| **Compute** | **Under an hour** on the laptop GPU. This is a genuinely small model |
| **Wins** | Lower latency, no audio leaves the phone until it fires, works offline, far fewer false activations |
| **Timeline** | 2 weeks |

This is the most *achievable* item on the list and the best value per hour spent.

### Priority 3 — Metric depth calibration for our camera

Depth Anything gives **relative** depth — it has no metres. Today we only get metres when a known
object is in shot to calibrate against.

| | |
|---|---|
| **What** | A small regression head mapping relative depth → metres, for one camera |
| **Data** | Paired captures against a laser rangefinder or a phone with a ToF sensor. ~2,000 samples |
| **Compute** | Minutes |
| **Caveat we'd state honestly** | This is **per-camera** calibration, not a general depth model. It would not transfer to a different phone without redoing it |

### Deliberately NOT on the list

Say this out loud — it shows judgement:

| | Why not |
|---|---|
| Training a detector from scratch | Strictly worse than YOLO11s and far more expensive. We'd be paying to lose |
| Training our own face-recognition model | InsightFace is trained on millions of identities. Ours would be worse and would carry real bias risk on a system that names people out loud |
| Training our own LLM | Not remotely proportionate. It answers occasional questions off the safety path |
| Training our own TTS | Solved. Nothing we'd add |

> *"The question isn't 'did you train a model'. It's 'did you train the RIGHT model'. Training a
> worse copy of something public is not engineering — it's a costume."*

## The counter, if pushed hard

> *"Here's a fair test of whether the work is real: **ask me about any failure in this system and
> I'll tell you what we measured, not what we assumed.**"*

Then have these ready — every one is a bug we found by measuring, not by reading code:

| What was reported | What it actually was |
|---|---|
| *"Everyone is recognised as Ayush"* | We compared **raw** face vectors against a threshold that only means anything for **unit-length** ones. Every score was multiplied by ~619, so the effective threshold became **0.00098** instead of 0.6074. A photo of strangers scored **83.4**; after the fix, **0.1286** — same image, same gallery. And it explained the second symptom too: "unknown" had become unreachable, which is why registration never fired |
| *"It ignores yes/no"* | The assistant asked *"register this person?"* and was then **structurally deaf to the answer** — the wake-word gate discarded any reply without a wake phrase |
| *"Only 3–5 fps"* | Foveated inference runs the detector **once per motion region**. Fine on a tripod; on a head-mounted camera every pixel is motion, so it paid N detections per frame. **1.4 fps and 17 seconds behind reality** |
| *"Gyro data keeps vanishing"* | Nine fields are published on a 0.5 Hz heartbeat while the app replaced its whole state on every 30 fps frame — wiping them 80 ms later |

**That list is the pitch.** Anyone can show a demo that works. Very few teams can tell you, with
numbers, exactly how theirs fails.

---

# PART 3 — QUESTIONS YOU WILL BE ASKED

### "Did you train any of the models?"
No, and we say so first. YOLO11s, Depth Anything V2 and InsightFace are public and pre-trained.
What we built is everything between them and the user. *(Then offer Priority 1 above as what we
*would* train, and why.)*

### "Then what's actually yours?"
Tracking, closing speed, time-to-collision, threat evaluation, depth **validity**, safety
arbitration, the speech layer, the phone transport and wire protocol, the face consent workflow,
the watchdog, and the measurement tooling that lets us prove all of it. About 862 automated tests
on the engine and 57 on the carer app.

### "Isn't this just YOLO with a wrapper?"
YOLO gives a box and a label. It does not tell you whether the object is dangerous, whether the
danger is increasing, whether your distance is believable, whether the user needs telling, what
words to use, or whether the sentence you composed two seconds ago is still true. Those are six
different questions and all six are our code.

### "Why not run it all on the phone?"
Three measured reasons: a phone GPU is several times slower — and slower means staler, which is
the whole problem; sustained load makes the phone **thermally throttle** (we measured it flipping
at 7.7 minutes, AP at 51.5 °C) exactly when you least want it slowing down; and the battery would
not survive a walk. **This is a real limitation, not a design victory** — today it needs a laptop
nearby, and making it wearable is the next engineering problem.

### "How do you know the distances are right?"
Often we don't, and the system says so. Three grades: measured, assumed, and no-range-at-all. An
assumed distance cannot trigger an emergency. *(Then the toothbrush story.)*

### "What if it says something wrong?"
Several independent checks: detections must persist across frames; a drift monitor rejects objects
that teleport; untrustworthy depth cannot escalate; a consensus agent votes on consequential
actions; the governance tier can veto on low confidence. None of that makes a wrong answer
impossible — it makes a *single* wrong answer insufficient to cause an emergency.

### "What happens if it crashes?"
The Rust watchdog is a separate process in a separate language, specifically so it survives the
thing it watches. **Honest limitation:** it notices and raises the alarm; there is no automatic
restart-and-resume, and we don't claim one.

### "Is the carer app showing real data?"
Yes — and we can show it. One live payload carries `fix_type: "phone GNSS"`, accuracy 100 m, real
coordinates, and — importantly — **`bearing_deg` and `speed_mps` are absent**, because the phone
didn't report them. A bearing of zero would be a claim of due north nobody made. The whole
repository has a mock-data audit classifying every occurrence; both apps contain **zero** mock
data in production paths.

### "Can the carer be anywhere?"
Same Wi-Fi, yes — proven, wirelessly, on a second phone. **Anywhere in the world, no.** That needs
a relay server, accounts and TLS: a different architecture, not a setting. We'd rather say that
than imply it works today.

### "How is this different from the apps that already exist?"
Most describe a scene on request. This one decides, continuously, whether to interrupt you — and
throws away its own advice when the world changes. Ask any of them what happens to a warning
composed two seconds ago. That question has no answer in most systems.

### "What's the single biggest weakness?"
It needs a laptop. Everything else is engineering; that one is architectural. Second is that a
public detector cannot name a kerb — which is exactly what Priority 1 above is for.

### "What isn't finished?"
The carer's spatial view has never been seen with real objects in it, remote guidance has not been
run end-to-end to a user's earpiece, and none of the voice work has been validated on the handset.
It's all in our verification table with the real-device column left honestly blank.

---

## The closing line

> *"We didn't set out to add more AI. We set out to make an assistant that says the right thing at
> the right moment — and that knows when to say nothing at all. The models are the easy part; they
> are downloadable. The judgement around them is the product, and it's the part we can show you
> failing safely."*
