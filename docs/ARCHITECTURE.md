# System Architecture

## End-to-End Signal Flow

```text
Android Sensor Bridge (apps/sensor_bridge, USB adb 9100->9000 or LAN Wi-Fi)
  ├── JPEG frames (with factory Camera2 intrinsics fx, fy, cx, cy)
  ├── 200 Hz Accelerometer/Gyro + 100 Hz Rotation Vector
  ├── 16 kHz Mono PCM Mic Audio (for wake word / ASR commands)
  └── GNSS Fix + Phone Battery + Thermal
        │
        ▼  ZMQ :5560 (phone_bridge_process.py)
FastAPI Orchestrator (services/orchestrator/main.py, :8000)
  ├── Vision Tier (native/vision_core blind_vision C++ or gpu_detector.py ONNX/CoreML/CUDA)
  ├── Depth Hazard Tier (depth_estimator.py — class-agnostic walls/kerbs/stairs)
  ├── Physics Engine (physics_engine.py — sub-ms in-process NumPy 2D TCPA/DCPA + ORCA-lite)
  ├── Motion & Speech (motion_state.py, speech_arbiter.py, speech_composer.py, audio.py -> :9001)
  ├── Cognitive / Routing (rag.py ChromaDB, agents.py Shadow/Devil's Advocate, routing.py)
  └── Routers (routers/{vision_ws,system,voice,navigation,spatial,face,admin}.py)
        │                              │                          │
        ▼ TCP :9000 (Bearer/AUTH)      ▼ :8000 WebSocket          ▼ /admin
Rust Safety Governance         Operator Console           Caregiver App
(native/safety_governance)     (apps/console :3000)       (apps/caregiver)
```

## Key Architectural Guarantees

1. **Single Vision Contract ([`packages/contracts/vision_contract.json`](../packages/contracts/vision_contract.json)):**
   `generate_contracts.py` emits matching constants, COCO classes, physical height/mass LUTs (no substring leaks like `"carrot"` -> `"car"`), and detection schemas into `native/vision_core/SafetyConstants.h` and `services/orchestrator/safety_contract.py`.
2. **In-Process Physics Default:**
   2D TCPA/DCPA, ORCA-lite crowd avoidance, erratism scaling, and trailer-swing math execute in-process via NumPy (`PHYSICS_BACKEND=native`) without ZMQ `:5555` hop latency; `services/julia_physics` remains available behind `PHYSICS_BACKEND=julia`.
3. **Priority-Preempted Spoken Guidance (`speech_arbiter.py` + `audio.py`):**
   Urgency >= `SPEECH_PREEMPT_URGENCY` cancels queued low-priority audio, sends an interrupt flag over the authenticated `:9001` TCP phone channel, and suppresses routine speech when older than `SPEECH_MAX_QUEUE_AGE_S`.
4. **Separate UI Audiences:**
   - **Operator Console (`apps/console`):** Developer & calibration Clinical Precision Matrix (live video feed, XAI trail, agent diagnostics, voice/goal triggers).
   - **Caregiver App (`apps/caregiver`):** Read-only-by-default street map / offline grid & aerial obstacle scene with explicit steering unlock + always-reachable Emergency `STOP` in both MAP and SCENE views.

