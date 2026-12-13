# Models we use vs. engineering we did

**Read this before answering any judge's question about originality.** The honest answer is more
impressive than the exaggerated one, and it is also the only one that survives follow-up questions.

---

## The one-sentence version

> **We did not invent the underlying AI models. We engineered the intelligence layer around them —
> deciding what to trust, what matters, how danger changes over time, what the user should hear,
> and how the complete system behaves when something goes wrong.**

---

## Part 1 — Third-party pre-trained models

Every model listed here is public and pre-trained by someone else. **We trained none of them. We
fine-tuned none of them.** Each entry below was verified present on disk on 2026-09-02.

| Model | Author | File on disk | Size | What it does here |
|---|---|---|---|---|
| **YOLO11s** | Ultralytics | `models/yolo11s.onnx` | 37,954,621 B | Names objects — 80 COCO classes |
| **Depth Anything V2 Small** | Depth-Anything team | `models/depth_anything_v2_small.onnx` | 99,060,839 B | Relative depth for obstacles YOLO cannot name |
| **InsightFace buffalo_s** | InsightFace (deepinsight) | `~/.insightface/models/buffalo_s/` | ~166 MB | Face detection + recognition |
| ├─ SCRFD `det_500m.onnx` | | | 2,524,817 B | Finds faces |
| └─ MobileFaceNet `w600k_mbf.onnx` | | | 13,616,099 B | 512-d face embedding |
| **Mistral-7B-Instruct v0.2** | Mistral AI | `models/mistral-7b-instruct-v0.2.Q4_K_M.gguf` | 4,368,439,584 B | Consensus vote on consequential actions |
| **LLaVA** (+ mmproj) | LLaVA team | `models/ggml-model-q4_k.gguf`, `mmproj-model-f16.gguf` | 4.08 GB + 624 MB | Scene description on request |
| **Haar cascade** | OpenCV | `models/haarcascade_frontalface_default.xml` | 930,127 B | C++ fallback face detection |
| **pyttsx3 / SAPI5** | Python + Microsoft | — | — | Speech synthesis |
| **gTTS** | Google | — | — | Indic-language speech |
| **SentenceTransformers** | UKPLab | — | — | Embeddings for episodic memory |
| **Llama 3 via Ollama** | Meta | external | — | Post-hoc chain-of-thought explanation |
| **MapLibre GL + OpenFreeMap** | MapLibre / OpenFreeMap | — | — | 3D vector map in the carer app |

### Things we deliberately do **not** claim

- We did not train, fine-tune, distil or quantise any of these ourselves.
- We did not invent YOLO, transformer depth estimation, ArcFace embeddings, or any architecture.
- The COCO class list is not ours and its limitations are not ours to fix by tuning.

## Part 2 — What our team actually engineered

This is where the work is. Every item names a real file.

### 2.1 The perception → decision layer

| Component | File | What it does |
|---|---|---|
| Vision source abstraction | `python_engine/vision_source.py` | One seam for webcam / C++ exe / phone. Enforces exclusivity so two live sources cannot silently fight |
| GPU detector integration | `python_engine/gpu_detector.py` | Runs the ONNX model *and reimplements the C++ kinematics, threat and mass contract line for line* so the two backends agree |
| Class-agnostic obstacles | `python_engine/depth_estimator.py` | Turns relative inverse depth into "something solid is close", with a **ratio** criterion rather than a percentile |
| Tracking | `gpu_detector._Track` | Frame-to-frame association; closing speed |
| Depth validity | `gpu_detector`, `main.py` | `depth_from_real_intrinsics` — every distance carries whether it came from a real focal length |
| Threat evaluation | `evaluate_threat` | Distance + closing speed + TTC + **trustworthiness** → hazard level |
| Physics dispatch | `main.py` ↔ `julia_engine/bridge.jl` | 45 ms budget, circuit breaker, `mass=0.0` estimate-it contract |

**The `depth_is_trustworthy` cap is one of the clearest pieces of original safety engineering
here.** A detection whose distance came from an *assumed* object height cannot trigger a STOP or an
SOS. See `SYSTEM_ARCHITECTURE.md` §3.5 for the toothbrush incident that produced it.

**The depth selection criterion is a ratio, not a percentile**, and both failure modes are real and
measured. Selecting "the nearest 15% of the corridor" always selects *something* — 1108 obstacles
across 1107 frames, an alarm that never stops. It also cannot see a *small* object, because the
percentile only lands inside the near region once that region exceeds 15% of the corridor: a pole
or doorframe edge a metre ahead is a few percent, precisely the hazard it exists for. Selecting by
`disparity >= corridor_median × DEPTH_NEAR_RATIO` is independent of how much area the obstacle
occupies, and took obstacle-bearing frames from 100% to **3%** on the same footage with YOLO still
naming everything it did before.

### 2.2 The audio safety layer — the most original part

| Component | File | What it does |
|---|---|---|
| Speech composition | `python_engine/speech_composer.py` | Builds the sentence from **structured detections**, not the telemetry string |
| No-numbers guarantee | `assert_speakable()` | Refuses any digit; degrades to `"Stop."` |
| Current-state supersession | `python_engine/speech_arbiter.py` | Generation **and** state token — the conjunction |
| Utterance classes | `speech_arbiter.py` | CRITICAL / INTERACTION / NAVIGATION / INFORMATION, with lifetimes |
| Preemption | `Arbiter.drop_for` | A hazard clears the queue; a question is not thrown away |
| Repetition control | `main.py` | `ROUTINE_MIN_GAP_S`, urgency-scaled reconfirmation |

Full treatment in `AUDIO_AND_SAFETY.md`. Nothing in this layer came from a paper or a library.

### 2.3 Phone transport

| Component | File | What it does |
|---|---|---|
| Android capture | `blind app/.../capture/*.kt` | Camera, IMU decimation, GPS, baro, audio, device state |
| Wire protocol | `blind app/.../wire/Protocol.kt` + `PROTOCOL.md` | 13-byte header, 8 packet types |
| Bridge process | `python_engine/bridges/phone_bridge_process.py` | Isolation so capture is never back-pressured |
| Clock domain | `vision_source.DeviceClock` | Phone boot epoch → laptop epoch |
| Audio downlink | `phone_audio_client.py` + `AudioPlaybackServer.kt` | With a peer-held verification, because adb accepts before it checks |

### 2.4 Governance and fault handling

| Component | File | What it does |
|---|---|---|
| Watchdog + SOS | `rust_governance/src/main.rs` | Independent tier; refuses to start without a real secret |
| Circuit breaker | `main.py julia_request` | 3 strikes, 5 s cooldown, one probe on expiry |
| Vision fallback chain | `main.py` | C++ → CUDA → explicitly blind, announced |
| Config robustness | `python_engine/env_config.py` | A bad tunable can never stop a safety system starting |
| In-flight guards | `main.py` | Every model call off the frame path has a floor, a flag and its own executor |

### 2.5 Face identity workflow

| Component | File | What it does |
|---|---|---|
| Gallery + thresholds | `face_recognition_service/gallery.py` | Two thresholds, approval gate, unit-norm enforcement |
| Diagnostics | `gallery.match_detail`, `service.py` | Per-candidate scores, threshold, margin, probe norm |
| Presence state machine | `python_engine/face_registration.py` | 5 s dwell with grace, timeouts, decline cooldown |
| Spoken enrolment | `main.py _enrol_face` | Consent + name before anything persists |

### 2.6 Measurement and honesty infrastructure

This is a contribution in its own right, and it is what makes every other claim checkable.

| Tool | File | What it proves |
|---|---|---|
| Latency benchmark | `tools/latency_benchmark.py` | P50/P95/P99 per stage, regression gate, median-of-3 |
| Detection viewer | `tools/detection_viewer.py` | Separates "found nothing" from "found it and the logic discarded it" |
| Phone viewer | `tools/phone_viewer.py` | Frame age + horizon, survives an orchestrator restart |
| Clock-domain probe | `tools/clock_domain_probe.py` | Disproved both mixed-domain and drift hypotheses |
| Gyro probe | `tools/gyro_probe.py` | Measured 200.3 Hz, 0 parse errors |
| Thermal probe | `tools/thermal_probe.py` | Real `dumpsys thermalservice`, never invented temperatures |
| Fake GPS publisher | `tools/fake_gps_publisher.py` | Real PROTOCOL packets so the *whole chain* is tested, not the widget |

## Part 3 — How to say this to a judge

> *"The object detector is YOLO11s from Ultralytics. The depth model is Depth Anything V2. Face
> recognition is InsightFace. We did not train any of them, and we would not claim to — they are
> the result of large research efforts with resources we do not have.*
>
> *What we built is everything between them and the user. A detector gives you a box and a label.
> It does not tell you whether that object is dangerous, whether the danger is increasing, whether
> the distance you computed can be trusted, whether the user needs to be told, what words to use,
> or whether the sentence you composed two seconds ago is still true. Those are the questions this
> project answers, and every one of them is our code.*
>
> *The clearest example is our audio arbiter. Speech takes two seconds; the camera runs at thirty
> frames a second. If you just play what you queued, you warn people about a world that no longer
> exists. If you naively discard anything that isn't from the newest frame, the system goes
> completely silent — we shipped that bug once and it passed 598 tests. What we built discards a
> warning only when a newer frame has seen the world actually change. No model does that for you."*

## Part 4 — Things a judge might catch us on, answered honestly

| Question | Honest answer |
|---|---|
| "Is that just YOLO with a wrapper?" | No. YOLO produces boxes and labels. Everything from distance validity through TTC, threat, arbitration, speech and fault handling is ours. But YOLO is genuinely doing the naming, and we do not claim otherwise |
| "Could you have used a smaller stack?" | Yes, and it would be worse. The multi-process split exists so a slow vision engine cannot throttle capture and a Python crash cannot take the watchdog with it |
| "Does the gyroscope help navigation?" | **No.** It is decoded at a verified 200.3 Hz and published as telemetry. Nothing in the navigation path consumes it. Saying otherwise would be false |
| "Is this real-time?" | The frame path is 28.69 ms P50. The **end-to-end** <50 ms target is **not met and cannot be met laptop-side** — see `docs/LATENCY_BUDGET.md`. Glass-to-glass is ~105 ms, dominated by capture and transport |
| "Did you train the face model?" | No. InsightFace buffalo_s, pre-trained. What we built is the gallery, the thresholds, the approval gate and the spoken enrolment workflow |
| "Is the C++ vision core used?" | It exists and works, but the live system runs the GPU path because the C++ MOG2 foveation collapses to 1.4–5.8 fps on a handheld camera. Both are in the repo; the trade is documented |
