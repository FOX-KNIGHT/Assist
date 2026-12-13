# Explaining this to someone who knows nothing about AI

Written for a school student, a family member, or a judge from outside computing. No jargon
without an immediate translation.

---

## The problem, in one picture

Close your eyes and try to walk across a room you don't know well.

You will do two things almost immediately. You'll slow right down, and you'll put your hands out.
Both are the same instinct: **you need to know what's ahead before you reach it.**

A white cane gives a blind person about one step of warning, at ground level, only where the cane
is swept. It cannot say *what* the thing is, whether it's moving, or whether the person walking
towards you is a stranger or your neighbour.

We built something that watches ahead and says one short, useful sentence at the right moment.

---

## The cast

Everyone in this system has one job.

| Piece | Think of it as | What it really is |
|---|---|---|
| The worn phone | **Eyes, ears and balance** | Camera, motion sensors, GPS, microphone, earpiece |
| The laptop | **The brain** | Where all the thinking happens |
| The AI models | **Specialist senses** | Ready-made programs: one names things, one judges distance, one recognises faces |
| Our algorithms | **Judgement** | The part that decides what matters — *this is what we built* |
| The safety arbiter | **The person who decides who speaks** | Stops the assistant babbling; makes urgent things jump the queue |
| The audio channel | **The voice** | The only way to reach someone who cannot see a screen |
| The carer's app | **A window** | Shows a family member where you are and whether it's working |
| The Rust watchdog | **A security guard on a separate shift** | Watches the brain, and raises the alarm if it stops |

The last one matters more than it sounds. The guard is deliberately a **different person on a
different shift** — a separate program in a separate language. If the brain freezes, something that
was not relying on the brain notices.

---

## The important idea

If you remember one thing, remember this:

> **Old information, said confidently, is worse than saying nothing.**

Here's why, with numbers a person can hold in their head:

- The camera takes about **30 pictures every second**.
- Saying one sentence out loud takes about **2 seconds**.

So while the assistant is saying *"person ahead"*, roughly **sixty new pictures** have arrived. The
person may have moved. A car may have appeared. The sentence being spoken describes a world that
has already gone.

That's not "a bit late". If you tell someone to step right, and the reason has moved, **you have
just walked them into something.** In the same calm, confident voice you use when you're right.

---

### The trap we fell into

The obvious fix is: *"only say things about the very newest picture."*

We tried it. **The system went completely silent.** Of course it did — by the time any sentence is
ready to speak, sixty newer pictures exist, so every sentence gets thrown away.

Worse: the mistake didn't show up. Our automated checks — 598 of them — all passed, because every
check asked *"did it correctly throw away the old sentence?"* and none asked *"did anything ever
come out?"*

**A silent safety system is worse than the bug it was meant to fix.**

### What we actually do

We throw a sentence away only when **both** things are true:

1. A newer picture exists, **and**
2. that newer picture shows something *different*.

So if a chair is still there across sixty frames, the warning about the chair is still true and
still gets spoken. But the moment the path clears, the pending warning dies instantly.

That one rule is the heart of the project.

---

## One complete example: a car appears

Follow it all the way through.

```
    A car turns into the road ahead
                │
                ▼
 1. CAMERA        the worn phone photographs it
                  and notes the exact instant
                │
                ▼
 2. TRAVEL        the picture goes down the cable
                  to the laptop — about 1/10 second
                │
                ▼
 3. NAMING        "that box is a car"           ← ready-made AI (YOLO)
                │
                ▼
 4. DISTANCE      "roughly 12 metres away"      ← our maths on the camera lens
                │
                ▼
 5. MEMORY        "it was 15 m in the last
                   picture — it's coming closer" ← our tracking
                │
                ▼
 6. DANGER        "closing fast; about 2 seconds
                   before it reaches us"         ← our physics
                │
                ▼
 7. TRUST         "is this distance believable?" ← OUR MOST IMPORTANT STEP
                │
                ▼
 8. PRIORITY      "urgent — clear the queue"     ← our arbiter
                │
                ▼
 9. WORDS         "Stop. Car ahead."             ← our sentence builder
                │                                   short; no numbers
                ▼
10. CHECK AGAIN   "is the car still there?"      ← checked the instant
                │                                   before speaking
                ▼
11. SPEAK         the phone says it in the earpiece
                │
                ▼
12. WINDOW        the carer's app updates
```

Steps 3 is somebody else's AI. **Steps 4 through 12 are ours.**

---

## Step 7 deserves its own story

The "is this believable?" check exists because of an embarrassing real failure.

The system works out distance the way you do when you see a familiar object: *"I know roughly how
tall a person is, so from how tall they look, I can tell how far away they are."*

That only works for objects whose size you know. Our object list didn't include **toothbrush**, so
the program used a catch-all guess of 1.5 metres tall.

A toothbrush is not 1.5 metres tall.

So the computer decided a toothbrush on a desk was **11 metres away**. On the next picture, the
box around it wobbled by five pixels — completely normal — and it "moved" to 10.4 metres. Do the
arithmetic and that's an object flying at you at **26 metres per second**, hitting you in under
half a second.

The system shouted **"STOP. TOOTHBRUSH AHEAD."** and sent an emergency alert to the carer.

Nobody had moved. Nothing was wrong with the camera, the AI, or the maths. Every step was correct
and the answer was nonsense, because one input was a guess nobody had chosen for that object.

**The fix isn't better maths. It's honesty.** Every distance now carries a note saying whether it
came from a real measurement or a guess. A guessed distance is still mentioned — but it is
**forbidden** from triggering an emergency.

That principle runs through the whole project: *a system that knows which of its own numbers to
trust is safer than one that is merely accurate on average.*

---

## Why it never says numbers out loud

You will never hear *"obstacle at 1.2 metres"*. You hear *"move slightly right to avoid a chair"*.

Three reasons:

1. **We often don't know the number that well.** Saying "1.2 metres" claims a precision we don't
   have.
2. **You can't do arithmetic while walking in traffic.** "Slightly right" is something a body can
   act on. "1.2 metres" is homework.
3. **For some obstacles there is genuinely no number.** The obstacle-spotter can tell that
   something solid is close without knowing *what* it is or *how far*. Those get called
   *"something"*, with no distance at all — rather than a plausible invented one.

---

## Why the phone doesn't just do everything itself

Fair question — phones are powerful.

- The AI models need a proper graphics card. On a phone they'd run several times slower, and
  slower means staler, and stale is the whole problem.
- A phone doing heavy AI **gets hot**, and a hot phone slows itself down to cool off — exactly
  when you need it most.
- The battery would not last a walk.

So the phone does what phones are genuinely excellent at — capturing sensors accurately and
stamping them with precise times — and sends that to a machine with a graphics card.

**That is a real limitation and we don't hide it.** Today this needs a laptop nearby. The honest
version of the pitch is: *this proves the reasoning layer works; making it wearable is the next
engineering problem, not a solved one.*

---

## What we made, and what we borrowed

Borrowed, and freely credited: the object namer, the distance judge, the face recogniser. These
are public, pre-trained, built by large research teams. **We trained none of them.**

Ours: everything that decides **what to trust, what matters, how danger changes over time, what
you should hear, and what happens when a piece breaks.**

An analogy that holds up:

> A ready-made AI model is like a very good pair of eyes.
> **Eyes don't keep you safe crossing a road. Judgement does.**
> We built the judgement.
