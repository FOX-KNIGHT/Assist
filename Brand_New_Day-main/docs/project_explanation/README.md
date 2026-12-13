# BlindAssistant — what it is, in plain language

> **Honesty rule for this whole directory.** Every claim here was checked against the source or a
> measurement taken on this machine. Where something is built but has not been validated on real
> hardware, it says so in those words. Where a number is quoted, the run that produced it is
> named. Nothing in this folder is aspirational.
>
> Last verified: **2026-09-02**. See `VERIFICATION_TABLE.md` for the per-feature status.

---

## What problem are we solving?

A blind person walking down a street is not short of *information*. They are short of information
**in time**.

A white cane finds an obstacle when the cane touches it — about one step of warning, at ground
level only, and only where the cane is swept. It cannot tell you that the thing ahead is a parked
scooter rather than a wall, that the person approaching is your neighbour, or that a car is
turning into the driveway you are about to cross.

Guide dogs solve much more of this, and are wonderful. They also cost a great deal, take up to two
years to train, are unavailable to most people who need one, and cannot be manufactured at scale.

So the gap is this:

> **Between "my cane just hit something" and "I can see the street", there is nothing.**

What is missing is a thing that watches continuously, decides what actually matters, and says one
short, useful sentence at the right moment. Not a description of everything — a *decision*.

That last part is the hard part, and it is the part this project is really about.

## What did we build?

A system that turns an ordinary Android phone and an ordinary laptop into a walking assistant.

- The **phone** is worn on the chest. It is the eyes, the ears and the balance organ: camera,
  gyroscope, accelerometer, GPS, barometer, microphone, and the speaker that talks to the user.
- The **laptop** is the brain. It runs the AI models and — much more importantly — all the
  reasoning *around* those models.
- A **second phone**, held by a family member or carer, runs a monitoring app showing where the
  person is and whether the system is healthy.

The person using it hears things like:

> *"Move slightly right to avoid a chair."*
> *"Stop. Person ahead."*
> *"Rahul is approaching."*

Short. No numbers. One thing at a time.

### What it is not

It is **not** a replacement for a white cane, and we do not present it as one. It is a second
source of information that arrives earlier than the cane does. The cane still finds the kerb.

## How does it work?

Think of it as three roles.

```
  THE PHONE                THE LAPTOP                THE CARER'S PHONE
  is the senses            is the brain              is the window

  camera, gyro,     -->    looks, measures,   -->    "she is here,
  GPS, mic, speaker        decides, speaks           the system is running"
```

Here is one real second of operation, end to end:

1. **The phone's camera** takes a picture, 25–30 times a second, and stamps each one with the
   exact instant it was captured.
2. **The picture travels** down the USB cable to the laptop. This takes about a tenth of a second,
   and we measure it rather than assume it.
3. **The laptop looks at the picture** with two different AI models at once. One names things it
   recognises ("person", "chair", "car"). The other estimates how *near* everything is, including
   things it cannot name — which matters, because no object-naming model in the world knows the
   word "kerb".
4. **The laptop works out what is happening over time.** A single picture cannot tell you whether
   a car is parked or coming at you. Comparing this picture with the last few can. That is where
   the danger estimate comes from.
5. **The laptop decides whether to speak at all.** This is the piece with the most engineering in
   it, and it mostly consists of deciding *not* to speak. An assistant that talks constantly is
   one the user learns to ignore, and a user who has learned to ignore it will also ignore the
   warning that mattered.
6. **If it speaks, the sentence is built from the current picture only.** Speech takes one to
   three seconds to say. The world moves during that time. A warning about a scene that has
   already changed is not a late warning — it is a *wrong* warning, and we treat it as one.
7. **The phone plays the sentence** through the user's earpiece.
8. **Meanwhile** the laptop sends a summary — position, frame rate, battery, temperature — to the
   carer's app.

### The idea that shaped the whole system

> **Old information delivered confidently is worse than no information.**

That single sentence explains most of the design decisions in this repository:

- why every picture keeps the phone's own capture timestamp rather than being stamped on arrival;
- why distances are re-estimated forward in time before any danger calculation;
- why the system never says a distance in metres out loud;
- why a queued sentence is thrown away when the world it described is gone;
- why the carer's app says **STALE** instead of showing a frozen dot labelled *Connected*;
- why a hazard whose distance was guessed from an assumed object height is forbidden from
  triggering an emergency.

## What is actually ours

We did not invent the AI models. They are public, pre-trained, and credited by name in
`MODELS_AND_TEAM_CONTRIBUTION.md`.

What we built is everything that decides **what to trust, what matters, how danger changes over
time, what the user should hear, and how the whole system behaves when a piece of it breaks.**

That distinction is set out honestly and in detail, with file paths, in
`PROOF_OF_ORIGINAL_ENGINEERING.md`.

## Where to go next

| If you want to… | Read |
|---|---|
| Explain this to someone with no technical background | `LAYMAN_EXPLANATION.md` |
| Understand the architecture | `SYSTEM_ARCHITECTURE.md` |
| Follow one frame from camera to speaker | `END_TO_END_SEQUENCE.md` |
| See every diagram in one place | `DIAGRAMS.md` |
| Understand face recognition and registration | `FACE_RECOGNITION_FLOW.md` |
| Understand why stale audio is dangerous | `AUDIO_AND_SAFETY.md` |
| Know which ports and protocols are real | `DATA_FLOW.md` |
| Know which models are ours and which are not | `MODELS_AND_TEAM_CONTRIBUTION.md` |
| Know the complexity of every model and algorithm | `COMPLEXITY_ANALYSIS.md` |
| **Pitch it, and answer "you didn't train anything"** | **`PITCH_AND_TRAINING_PLAN.md`** |
| Prepare for judges' questions | `JUDGE_QA.md` |
| Run the live demo | `DEMO_SCRIPT.md` |
| Know exactly what is proven and what is not | `VERIFICATION_TABLE.md` |
| Know where every piece of test/demo data lives | `MOCK_DATA_AUDIT.md` |
