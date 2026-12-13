# Diagrams

Every diagram below describes **this** system, not a generic AI architecture. All Mermaid renders
on GitHub, in VS Code, and in Claude artifacts without a plugin.

---

## 1. High-level architecture

```mermaid
flowchart TB
    subgraph PHONE["📱 WORN PHONE — blind app (Kotlin + Flutter)"]
        CAM[Camera<br/>hardware JPEG]
        IMU[IMU 200 Hz<br/>accel · gyro · rotation]
        GPS[GNSS]
        BARO[Barometer]
        MIC[Microphone]
        SPK[Earpiece]
    end

    subgraph TRANSPORT["🔌 TRANSPORT — USB, two adb forwards"]
        UP["phone:9000 → laptop:9100<br/>sensors, 13-byte header"]
        DOWN["laptop:9101 → phone:9001<br/>guidance audio, WAV"]
    end

    BRIDGE["phone_bridge_process.py<br/>separate process — capture must never<br/>be back-pressured by a slow engine"]

    subgraph ENGINE["💻 LAPTOP — python_engine/main.py :8000"]
        VS[vision_source.py<br/>the single seam]
        DET[DETECTION<br/>YOLO11s · ONNX CUDA]
        DEP[DEPTH<br/>Depth Anything V2]
        TRK[TRACKING<br/>association · closing speed]
        TTC[TTC + LETHALITY<br/>Julia :5555]
        THR[THREAT<br/>+ depth trustworthiness]
        SAF[SAFETY ARBITER<br/>speech_arbiter.py]
        SPC[SPEECH<br/>speech_composer.py]
        FACE[FACE — advisory<br/>sidecar :8001]
    end

    RUST["🦀 GOVERNANCE :9000<br/>watchdog · SOS · black box"]
    ADMIN["📱 CARER APP<br/>read-only map + health"]
    DASH["🖥️ ui_dashboard :3000"]

    CAM & IMU & GPS & BARO & MIC --> UP --> BRIDGE
    BRIDGE -->|"ZMQ PUB :5560"| VS
    VS --> DET --> TRK --> TTC --> THR --> SPC --> SAF
    VS --> DEP --> THR
    VS -.->|"dispatched, never awaited"| FACE
    FACE -.-> SAF
    SAF --> DOWN --> SPK
    ENGINE -->|"TCP :9000"| RUST
    ENGINE -->|"/ws/telemetry"| ADMIN
    ENGINE -->|"/ws/telemetry"| DASH

    style SAF fill:#c62828,color:#fff
    style THR fill:#ef6c00,color:#fff
    style RUST fill:#5d4037,color:#fff
    style FACE stroke-dasharray: 5 5
```

## 2. Frame processing pipeline, with measured cost

```mermaid
flowchart LR
    A["JPEG bytes<br/>+ capture_ns"] --> B["decode<br/>1.79 ms"]
    B --> C["YOLO11s<br/>11.87 ms"]
    B --> D["Depth Anything<br/>12.79 ms"]
    C --> E[track + associate]
    D --> E
    E --> F["forward-predict<br/>depth by frame AGE"]
    F --> G{high-hazard<br/>vehicle?}
    G -->|yes| H["Julia TTC<br/>45 ms budget"]
    G -->|no| I
    H --> I["evaluate_threat<br/>+ trustworthiness"]
    I --> J[compose sentence]
    J --> K[arbiter]

    style F fill:#ef6c00,color:#fff
    style I fill:#c62828,color:#fff
```

`process_frame_total` P50 **28.69 ms**, P95 42.31, P99 44.40 — RTX 3050, real 20 KB phone frame,
median of 3, measured 2026-09-02.

**Forward-prediction is highlighted because its error is directional**: stale depth always reports
hazards *further away than they are*.

## 3. Audio safety pipeline — the supersession rule

```mermaid
flowchart TD
    P[perception cycle N] --> OBS["observe(generation, state_token)<br/>EVERY frame, speaking or not"]
    P --> C{anything<br/>to say?}
    C -->|no| OBS
    C -->|yes| E[build SpeechEvent<br/>frame_id · capture_ts · kind<br/>generation · state_token]
    E --> AD[admit + drop_for]
    AD --> Q[(queue)]
    Q --> W[worker reaches it<br/>1-3 s later]
    W --> S{should_speak?}

    S --> S1{"newer generation<br/>AND changed state?"}
    S1 -->|both true| DROP1[DISCARD — superseded]
    S1 -->|either false| S2{expired for<br/>its kind?}
    S2 -->|yes| DROP2[DISCARD — expired]
    S2 -->|no| PLAY[SPEAK<br/>log frame_age]

    OBS -.->|updates 'now'| S1

    style DROP1 fill:#c62828,color:#fff
    style DROP2 fill:#c62828,color:#fff
    style PLAY fill:#2e7d32,color:#fff
    style S1 fill:#ef6c00,color:#fff
```

The conjunction at the orange node is the whole design. **Newer-frame alone → mute. Changed-state
alone → nothing ever expires.**

## 4. Utterance priority

```mermaid
flowchart TD
    NEW[new utterance] --> K{kind?}
    K -->|CRITICAL| CR["clear every queued item<br/>EXCEPT critical and interaction"]
    K -->|INTERACTION| IN["queue — survives preemption<br/>a question must reach an answer"]
    K -->|NAVIGATION| NA["replace any queued navigation<br/>single-slot: no backlog"]
    K -->|INFORMATION| IF["queue — first to be dropped<br/>e.g. 'Rahul is approaching'"]

    CR --> SPEAK[speaker]
    IN --> SPEAK
    NA --> SPEAK
    IF --> SPEAK

    NOTE["non-speech control items<br/>(voice profile change)<br/>are NEVER dropped"] -.-> SPEAK

    style CR fill:#c62828,color:#fff
    style IF fill:#607d8b,color:#fff
```

## 5. Face recognition flow

```mermaid
flowchart TD
    F[camera frame] --> R{"rate limit<br/>2 s since last?"}
    R -->|no| SKIP[skip silently]
    R -->|yes| AGE{"frame < 450 ms old?"}
    AGE -->|no| SKIP2[skip — about to be superseded]
    AGE -->|yes| DISP["create_task — DO NOT await<br/>frame path continues NOW"]

    DISP --> SVC["sidecar :8001"]
    SVC --> DET{face detected?}
    DET -->|no| NF["face_detected: false<br/>← NOT the same as 'unknown person'"]
    DET -->|yes| EMB["align 112×112 → w600k_mbf<br/>→ 512-d → L2 NORMALISE"]
    EMB --> SIM["cosine vs gallery<br/>best score PER PERSON"]
    SIM --> TH{"score ≥ 0.6074?"}
    TH -->|no| UNK["state: unknown<br/>person: None"]
    TH -->|yes| AP{approved?}
    AP -->|yes| KN["state: known → say the name"]
    AP -->|no| SEEN["state: seen<br/>'you have met them before'"]

    style EMB fill:#2e7d32,color:#fff
    style UNK fill:#ef6c00,color:#fff
    style NF fill:#607d8b,color:#fff
```

The green node is where the *"everyone is Ayush"* bug lived. It returned the **raw** embedding
(‖v‖≈25) where the threshold assumes unit length, multiplying every score by ~619 and making the
effective threshold 0.00098.

## 6. Registration state machine

```mermaid
stateDiagram-v2
    [*] --> NO_FACE
    NO_FACE --> TRACKING: face present, not known
    TRACKING --> TRACKING: still present
    TRACKING --> NO_FACE: gone > 1.2 s grace
    TRACKING --> ANNOUNCE: recognised
    ANNOUNCE --> NO_FACE: 30 s per-person cooldown

    TRACKING --> ASK: unknown, present ≥ 5.0 s
    ASK --> NAME: "yes"
    ASK --> ENROL: "yes, this is Priya"
    ASK --> DECLINED: "no"
    ASK --> ASK: unclear — ask once more
    ASK --> NO_FACE: 20 s timeout

    NAME --> ENROL: valid name
    NAME --> NAME: not understood
    NAME --> DECLINED: "cancel"
    NAME --> NO_FACE: 20 s timeout — NOTHING enrolled

    ENROL --> DONE: /enroll + /approve
    DONE --> NO_FACE: "Registered Rahul."
    DECLINED --> NO_FACE: silent 300 s
```

## 7. Admin telemetry and its four honest states

```mermaid
flowchart TD
    ENG["orchestrator<br/>rust_heartbeat_loop, 2 s clock"] -->|"/ws/telemetry"| APP[admin_app]

    APP --> M{message arrived?}
    M -->|never| DOWN["DISCONNECTED<br/>retry 1 s → 15 s backoff"]
    M -->|yes| T{"was it type<br/>'telemetry'?"}

    T -->|"no — system_log,<br/>audio_spectrogram"| ND
    T -->|yes| STAMP[stamp lastTelemetryAt]

    STAMP --> Q{"< 8 s since<br/>the last one?"}
    Q -->|yes| LIVE[LIVE]
    Q -->|no| STALE[STALE]

    ND{"any telemetry<br/>ever?"} -->|no| NODATA["NO DATA<br/>socket up, engine silent"]
    ND -->|yes| Q

    style DOWN fill:#c62828,color:#fff
    style STALE fill:#ef6c00,color:#fff
    style NODATA fill:#607d8b,color:#fff
    style LIVE fill:#2e7d32,color:#fff
```

**Measured on the live socket, 12 seconds, 2026-09-02: 628 `system_log`, 48 `audio_spectrogram`,
6 `telemetry`.** A ~100:1 ratio — which is why freshness must be keyed on the telemetry branch
only. Judging it by "did anything arrive" reports a healthy link for as long as the engine keeps
logging, while the carer watches a frozen dot labelled *Connected*.

## 8. Failure and recovery

```mermaid
flowchart TD
    subgraph JU["Julia unavailable"]
        J1[timeout] --> J2[3 strikes] --> J3["breaker OPEN 5 s"]
        J3 --> J4["skip in µs — do not pay<br/>45 ms/frame to learn nothing"]
        J4 --> J5["navigation continues on<br/>distance + closing speed"]
    end

    subgraph FA["Face sidecar unavailable"]
        F1[connection refused] --> F2["return None, log at debug"]
        F2 --> F3["SAFETY PATH UNAFFECTED<br/>advisory by construction"]
    end

    subgraph VI["Vision backend unavailable"]
        V1["C++ core fails"] --> V2["try CUDA detector"]
        V2 --> V3["still fails → mock-blind<br/>ANNOUNCED, not silent:<br/>'THE SYSTEM IS BLIND'"]
    end

    subgraph PY["Orchestrator dies"]
        P1["heartbeats stop"] --> P2["Rust watchdog notices<br/>independent poll loop"]
        P1 --> P3["carer app → DISCONNECTED<br/>last position kept, dimmed"]
    end

    subgraph AU["Phone audio send fails"]
        A1["send fails"] --> A2["fall back to laptop<br/>for THIS utterance, and say so"]
        A2 --> A3["silence would be read as<br/>'the path is clear'"]
    end

    style V3 fill:#c62828,color:#fff
    style A3 fill:#ef6c00,color:#fff
```

## 9. Model vs team contribution

```mermaid
flowchart TB
    subgraph THIRD["🔵 THIRD-PARTY, PRE-TRAINED — we trained none of these"]
        Y["YOLO11s<br/>Ultralytics"]
        D["Depth Anything V2<br/>Depth-Anything team"]
        I["InsightFace buffalo_s<br/>SCRFD + MobileFaceNet"]
        M["Mistral-7B · LLaVA · Llama 3"]
        T["pyttsx3 · gTTS · SentenceTransformers"]
    end

    subgraph OURS["🟢 OUR ENGINEERING"]
        direction TB
        O1["depth VALIDITY<br/>which distances can be trusted"]
        O2["tracking · closing speed · TTC"]
        O3["threat evaluation<br/>+ trustworthiness cap"]
        O4["CURRENT-STATE SUPERSESSION<br/>the arbiter"]
        O5["speech composition<br/>no numbers, one obstacle"]
        O6["phone transport · wire protocol<br/>clock-domain correction"]
        O7["face gallery · thresholds<br/>approval gate · spoken enrolment"]
        O8["governance · circuit breakers<br/>fallback chains"]
        O9["latency measurement<br/>+ regression gate"]
    end

    Y --> O2
    D --> O1
    I --> O7
    M --> O8
    T --> O5
    OURS --> USER["what the user actually hears"]

    style THIRD fill:#e3f2fd
    style OURS fill:#e8f5e9
    style O4 fill:#2e7d32,color:#fff
```

> A ready-made model is a very good pair of eyes.
> **Eyes do not keep you safe crossing a road. Judgement does.**

## 10. ASCII fallback — for slides that cannot render Mermaid

```
                    PHONE  (worn)
                      │
      camera · IMU · GPS · baro · mic · speaker
                      │
              TCP over USB (adb)
                      │
                      ▼
                  TRANSPORT
              phone_bridge_process
                      │  ZMQ :5560
                      ▼
          ┌───────────────────────────┐
          │      PYTHON ENGINE        │
          │                           │
          │   ├── DETECTION   YOLO11s │
          │   ├── DEPTH       DAv2    │
          │   ├── TRACKING            │
          │   ├── TTC         Julia   │
          │   ├── THREAT              │
          │   ├── SAFETY      arbiter │
          │   ├── FACE        :8001   │
          │   └── SPEECH              │
          └────┬─────────────────┬────┘
               │                 │
               ▼                 ▼
        PHONE AUDIO         ADMIN APP
        (the user)          (the carer)
```
