# One frame, end to end

This is the real runtime path, in the real order, with the real transports. Every participant here
is a process or module that exists in the repository.

---

## The main sequence

```mermaid
sequenceDiagram
    autonumber
    participant Ph as Phone<br/>(blind app)
    participant Br as Phone Bridge<br/>phone_bridge_process.py
    participant Or as Orchestrator<br/>main.py
    participant Det as Detector<br/>gpu_detector.py
    participant Dep as Depth<br/>depth_estimator.py
    participant Trk as Tracker<br/>gpu_detector._Track
    participant Ju as Physics<br/>bridge.jl
    participant Th as Threat<br/>evaluate_threat
    participant Sp as Speech<br/>speech_composer
    participant Ar as Arbiter<br/>speech_arbiter
    participant Ru as Governance<br/>rust main.rs
    participant Ad as Admin app<br/>admin_app

    Ph->>Ph: capture frame, stamp with<br/>elapsedRealtimeNanos
    Ph->>Ph: hardware JPEG encode
    Ph->>Br: TCP :9000 → adb :9100<br/>13-byte header + payload
    Br->>Or: ZMQ PUB :5560<br/>header left INTACT

    Or->>Or: drain to NEWEST frame
    Or->>Or: DeviceClock: phone epoch → laptop epoch
    Or->>Or: jpeg_decode  (1.79 ms)

    Or->>Det: detect(frame)
    Det-->>Or: boxes, COCO labels, confidence  (11.87 ms)
    Or->>Dep: near-obstacle pass
    Dep-->>Or: relative inverse depth  (12.79 ms)

    Or->>Trk: associate with previous frames
    Trk-->>Or: track ids, closing speed

    Or->>Or: forward-predict every depth<br/>by the frame's AGE

    alt high-hazard vehicle
        Or->>Ju: ZMQ REQ :5555, mass=0.0 sentinel
        Ju-->>Or: TTC, lethality  (45 ms budget)
    else circuit breaker open
        Or->>Or: skip in microseconds, do not pay the timeout
    end

    Or->>Th: distance, closing speed, TTC,<br/>depth_is_trustworthy
    Th-->>Or: hazard level (assumed height ⇒ capped at MEDIUM)

    Or->>Sp: compose from STRUCTURED detections
    Sp-->>Or: "Move slightly right to avoid a chair."
    Note over Sp: assert_speakable() — no digits

    Or->>Ar: observe(generation, state_token)
    Or->>Ar: admit(event)
    Ar-->>Or: queued / superseded / preempted

    Ar->>Ph: WAV over laptop:9101 → phone:9001
    Ph->>Ph: speak to the user

    par telemetry, on its own 2 s clock
        Or->>Ru: TCP :9000, AUTH + heartbeat JSON
        Ru-->>Or: ACTION: OK | THROTTLE | SOS_DISPATCH | …
        Or->>Ad: /ws/telemetry over LAN
        Ad->>Ad: LIVE / STALE / NO DATA / DISCONNECTED
    end
```

## Three rules in that diagram that produce silently wrong behaviour if broken

**1. Never re-stamp on arrival.** `Frame.capture_ns` is the *device* clock. IMU arrives ~1 ms old
and frames ~100 ms old; fusing them by arrival order puts head pose about 100 ms ahead of the
scene it is supposed to describe.

**2. The device clock is not this machine's clock.** `capture_ns` is the phone's
`elapsedRealtimeNanos`, counting from *its* boot. Subtracting it from `time.monotonic_ns()`
subtracts two unrelated epochs. `DeviceClock` estimates the offset from the freshest packet the
link has delivered, and `Frame.clock_offset_ns` carries it alongside the untouched stamp.

**3. Forward-predict before reasoning.** Every `depth_m` is extrapolated by the frame's age before
the TTC dispatch. The error is *directional*: stale depth always reports hazards **further away
than they are**, which is the dangerous direction.

## The face recognition branch — deliberately off to one side

```mermaid
sequenceDiagram
    autonumber
    participant Or as Orchestrator
    participant FS as Face sidecar :8001
    participant Dlg as FaceRegistrationDialogue
    participant Mic as mic_listener (separate process)
    participant Ph as Phone speaker

    Note over Or: runs AFTER every safety decision is committed
    Or->>Or: rate limit — max once per 2 s
    Or->>Or: skip if frame already > 450 ms old
    Or-)FS: create_task, DO NOT await
    Note over Or: the frame path continues immediately

    FS->>FS: SCRFD detect → align → w600k_mbf embed
    FS->>FS: L2-normalise, cosine vs gallery
    FS-->>Or: {state, name, score, threshold, margin, face_detected}

    alt known and 30 s cooldown elapsed
        Or->>Ph: "Rahul is approaching."  (INFORMATION)
    else unknown, face present ≥ 5 s
        Or->>Dlg: note_face(face_detected=True, state="unknown")
        Dlg-->>Or: "Do you want to register them?"  (INTERACTION)
        Or->>Ph: speak the question
        Mic->>Or: "Yes"
        Or->>Ph: "What is their name?"
        Mic->>Or: "Rahul"
        Or->>FS: POST /enroll then POST /approve
        Or->>Ph: "Registered Rahul."
    end
```

**Why the dispatch is not awaited.** It used to be. Every frame that triggered it carried the
sidecar's whole round trip — up to a 500 ms client timeout — inside its own latency, plus a
redundant JPEG decode and re-encode measured at 4.56 ms P50 that also *inflated* the payload by
39% (43,852 → 26,912 bytes) by recompressing at OpenCV's default quality instead of the phone's.
Face identity runs after every safety decision is committed and nothing waits on it. Work like
that must not sit in the critical path at all.

## Failure and recovery

```mermaid
sequenceDiagram
    autonumber
    participant Ph as Phone
    participant Or as Orchestrator
    participant Ju as Julia
    participant FS as Face sidecar
    participant Ru as Rust
    participant Ad as Admin app

    Note over Or,Ju: physics unavailable
    Or->>Ju: REQ :5555
    Ju--xOr: no reply
    Or->>Or: strike 1..3 → breaker OPEN for 5 s
    Note over Or: subsequent frames skip in microseconds<br/>rather than paying 45 ms each to learn nothing
    Or->>Or: navigation continues on distance + closing speed

    Note over Or,FS: face recognition unavailable
    Or-)FS: POST /recognize
    FS--xOr: connection refused
    Or->>Or: return None, log at debug, carry on
    Note over Or: SAFETY PATH IS UNAFFECTED — advisory by construction

    Note over Ph,Or: camera stops
    Ph--xOr: no frames
    Or->>Or: "produced no frame for 5 s" every 5 s
    Or->>Or: speech skips frames older than 600 ms

    Note over Or,Ad: orchestrator dies
    Or--xAd: socket closes
    Ad->>Ad: LinkState.down → DISCONNECTED
    Ad->>Ad: capped exponential backoff 1 s → 15 s
    Ru->>Ru: heartbeat stops arriving → watchdog

    Note over Or,Ad: orchestrator returns
    Ad->>Or: reconnect
    Ad->>Ad: CONNECTING — not LIVE
    Or->>Ad: first telemetry message
    Ad->>Ad: NOW live
```

That last exchange is the important one, and it is a fix rather than a design: the app used to
publish `live` the moment the socket opened, so it announced a healthy link before a single byte
had arrived — and kept announcing it against a backend that accepted the connection and then sent
nothing. See `../project_explanation/DATA_FLOW.md` §"Why freshness is keyed on telemetry".
