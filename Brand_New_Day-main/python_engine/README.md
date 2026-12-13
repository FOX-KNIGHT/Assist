# `python_engine/` — the orchestrator

The only always-on process. A FastAPI application that owns the camera seam, GPU inference, sensor
fusion, the agent layer, memory, audio DSP, speech, routing, and every IPC boundary to the other
four tiers.

**Entry point: `run_server.py`.** Never `python -m uvicorn main:app` — see BOOT-06 below.

```powershell
uv run python run_server.py          # or: python run_server.py
pytest tests/ -q
```

---

## Module map

### The frame path (read these first)

| File | Lines | What it does |
|---|---|---|
| **`main.py`** | 4922 | The FastAPI app and `ConnectionManager`. `_process_video_frame_inner` (line 1412) is the whole frame pipeline, ~1200 lines, with numbered stage comments. Also: `SystemLogHub` (tails every process log into telemetry), `UDPProtocol`, and the six background loops — `vision_capture_loop`, `audio_ingestion_loop`, `udp_telemetry_loop`, `rust_heartbeat_loop`, `zmq_hub_loop`, `memory_cleanup_loop`, `system_log_tail_loop`. |
| **`vision_source.py`** | 1432 | **The single seam every camera frame enters through.** `WebcamSource`, `StandaloneExeSource`, `PhoneBridgeSource`, selected by `VISION_SOURCE`. Owns `Frame`, `CameraIntrinsics`, `DeviceClock`, packet decoding against `PROTOCOL.md`, IMU/GPS/baro/audio/devstate ingestion, quaternion slerp for head pose, and `forward_predict()`. `VisionSourceManager.check_exclusive()` refuses two live sources (AR-01). |
| **`gpu_detector.py`** | 654 | YOLO11s on ONNX Runtime CUDA. A deliberate *reimplementation of the C++ contract*, not a redesign — its docstring cites the exact C++ line each constant and formula came from. Letterbox + NMS decode, greedy IoU tracker, pinhole depth/lateral, velocity + TTC, `evaluate_threat`, the HAZARD-01 trust gate, box overlay. Proves CUDA with a real probe inference because ORT falls back to CPU silently. |
| **`depth_estimator.py`** | 325 | Depth Anything V2 Small. Class-agnostic near-obstacle detection for the hazards COCO has no class for. Emits relative inverse depth; recovers metric scale opportunistically from trustworthy YOLO boxes, and reports `depth_m: None` when it cannot. |
| **`perception.py`** | 1050 | Classical CV, cadence-gated. `IndicClassAdapter`, `PeripheralVisionOverride`, crowd fluidity, staircase metronome, foothold trajectory, solar shadow heading + `solar_position`, micro-navigation, OCR in the wild, `DoorHingeTracker`, weather-artifact removal, `LensDistortionCorrector`, glare reduction, tactile-paving and wet-floor detection, bus-number reading, shelf scan, pill counting. |
| **`spatial_state.py`** | 171 | Turns detections into the `spatial` telemetry block the caregiver app's aerial view renders. Carries a `measured` / `assumed` / `relative` depth-kind flag so the UI can draw unmeasured things as unmeasured. |
| **`motion_state.py`** | 291 | `ActivityClassifier` — walking / still / vehicle plus posture, from accelerometer magnitude, zero-crossing rate, gravity direction and barometric pressure over a 3 s window. |

### Reasoning and output

| File | Lines | What it does |
|---|---|---|
| `agents.py` | 940 | 17 agents. See the master README §3.3 for the full table. The important ones: `ShadowEvaluatorAgent` (rigid deterministic veto, runs *before* the vote), `multi_prompt_consistency_agent` (2/3 Byzantine vote on Mistral-7B — **must stay off the frame path**), `SymbioticHITLAgent`, `EpistemicUncertaintyQuantifier`, `CognitiveLoadMonitor`, `ExplainableAI`. |
| `speech_composer.py` | 209 | `compose()` builds every utterance as `[safe direction] + [object]`. `assert_speakable()` **refuses any string containing a digit**. |
| `speech_arbiter.py` | 238 | Supersession by perception generation and state token, urgency preemption, queue-age expiry, `drop_for()`. Stops the system narrating a scene that no longer exists. |
| `assistant_state.py` | 318 | The floor-holding state machine: greeting → navigating → awake → settings → registration → safety override. `may_speak(category)` gates routine speech. |
| `audio.py` | 1796 | `AudioProcessor` (25 DSP methods — Doppler, acoustic SLAM, honk filtering, panic/distress detection, MFCC biometrics, diarization lock, wind cancellation, beamforming, VAD, proxemics) and `TTSMixer` (speech worker thread, arbitration, HRTF spatialisation with the real MIT KEMAR set, bone-conduction EQ, prosody, dual-track override, colour-to-pitch). |
| `guidance.py` | 304 | The operator→user guidance channel. `parse_command`, `arbitrate` (local perception decides whether the user hears an operator's instruction), `GuidanceChannel`. There is deliberately **no free-text option** — arbitrary operator text reaching a speech engine pointed at a blind pedestrian is a remote-code-execution problem wearing a different hat. |
| `wake_word.py` | 132 | `WakeGate` — per-word similarity ratio, not exact phrase matching. 12 s follow-up window. |
| `mic_listener.py` | 469 | `UtteranceSegmenter` (RMS endpointing over 20 ms PCM packets), `listen_from_phone`, `listen_from_local_mic`, `_recognize_and_forward`. |
| `face_registration.py` | 425 | `FaceRegistrationDialogue` — consent-first enrolment. Asks, waits, parses affirmative/negative/name, auto-pauses when multiple people are present. |
| `vision.py` | 241 | `CognitiveVisionEngine` — LLaVA VQA for medication integrity, currency authentication, poetic scene description; multi-frame super-resolution; foliage penetration filter. Returns `[OFFLINE — VLM model not loaded]` / `[DEMO MODE — NOT A REAL VERIFICATION]` rather than a plausible-looking result. |
| `rag.py` | 951 | `RAGOrchestrator` over ChromaDB. Syntactic chunking, capacity enforcement, forgetting-curve cleanup, proactive self-querying, temporal consistency, cross-lingual query, emotionally-aligned recall, OCR localisation. `LexicalEmbeddingFunction` is the honest degraded mode when `sentence-transformers` is absent. |
| `routing.py` | 897 | `RoutingEngine` (NetworkX, multi-objective, micro-branch replanning, NMEA/RTK parsing, map-matching, waypoints, platoon step, safe-haven routing, progressive independence) and `ADLMonitor`. |
| `memory_consolidation.py` | 181 | Daily consolidation, post-trip spatial debriefing, semantic pruning. |
| `llm_factory.py` | 32 | `get_llm()` — Gemini when `GOOGLE_API_KEY` is set, else local Ollama `llama3`. |

### Plumbing

| File | Lines | What it does |
|---|---|---|
| `run_server.py` | 69 | **BOOT-06.** The uvicorn CLI builds the event loop *before* importing the app, so `main.py`'s `WindowsSelectorEventLoopPolicy` never applies and every `zmq.asyncio` call dies at runtime while HTTP keeps serving. This file sets the policy, then serves. |
| `env_config.py` | 88 | `env_float` / `env_int` / `env_bool` / `env_str` with a single `_raw()` reader. CFG-01. |
| `model_paths.py` | 19 | Resolves `models/` relative to the repo root. **Note ASSET-01:** the C++ `GetModelsDir()` walks up from the *loaded module's* directory and can resolve somewhere else. |
| `phone_audio_client.py` | 250 | Laptop → phone guidance audio. `_verify_peer_held()` is the fix for the silent-phone incident: `adb forward` accepts a connection locally *before* checking anything is listening on the phone, so `connect()` and `sendall()` both succeed into a buffer adb discards. Only a *held* connection is proof. |
| `physical_hardware_client.py` | 84 | WebSocket client for an external hardware rig; `trigger_haptic_motor` exists and is currently unwired. |
| `gpu_detector.py` helpers | — | `known_physical_height_m`, `height_is_known`, `estimate_dynamic_mass`, `evaluate_threat`, `draw_detections`, `HAZARD_COLOURS` — the last shared with `tools/detection_viewer.py` so a box the operator sees and a `hazard_level` in the log are always the same claim. |
| `calibrate_camera.py` | 72 | OpenCV chessboard calibration → `camera_intrinsics.yml`. **Not yet run** — the C++ path uses a generic focal length until it is. |
| `setup.py` | 35 | pybind11 build for `blind_vision`. **Hardcodes `d:\DRDO\...`** unless `OPENCV_INCLUDE_DIR` / `OPENCV_LIB_DIR` / `BLIND_ASSISTANT_SOURCE_DIR` are set; `build_ext.bat` sets them. |
| `mock_cpp_publisher.py` | 106 | Dev stand-in for the C++ ZMQ PUSH feed on :5554. Emits `type: "telemetry"` — without it the Rust heartbeat gate never fires. |
| `mock_julia_server.py` | 139 | Dev stand-in for `bridge.jl`. Answers each request type differently, because a mock that returns one payload for everything is actively misleading. |
| `mock_dashboard_subscriber.py` | 31 | Minimal ZMQ SUB for debugging. |
| `test_phase0_websocket.py`, `test_phase1.py` | 58, 198 | Legacy phase tests, still run by CI alongside `tests/`. |

### Artifacts present in this checkout

`blind_vision.cp311-win_amd64.pyd` (227,840 B, built), `chroma_db/` (the live vector store),
`chroma_db.incompatible-bak/` (a broken migration), `llama.log`, `pytest.ini`, `requirements.txt`,
`requirements-optional.txt`, a `.venv`.

---

## Dependencies

`requirements.txt` is deliberately split into **required** and **optional**, because a lean edge
install used to pull ~3 GB to run a FastAPI server that degrades gracefully without any of it.

**Required** — fastapi, uvicorn, websockets, pyzmq, python-dotenv, psutil, httpx, opencv-python,
numpy, Pillow, pybind11, scipy, librosa, pydub, **slab** (bundles the real MIT KEMAR HRTF dataset,
so no download at runtime), soundfile, gTTS, pyttsx3, chromadb, networkx, twilio, pytest.

**Optional** (`requirements-optional.txt`), each with a guarded import and a documented degradation:

| Package | Degradation without it |
|---|---|
| `torch`, `transformers` | Zero-shot fallback drops to keyword matching |
| `sentence-transformers` | RAG falls back to lexical hashing **and says so** (GAP-7) |
| `llama-cpp-python` | VLM features return `[OFFLINE — VLM model not loaded]` |
| `langchain*` | `llm_factory` unavailable |
| `pytesseract` | OCR features off |
| `pyaudio`, `SpeechRecognition` | Local mic path off; the phone mic path still works |
| `ultralytics` | Only needed to re-export the ONNX |

`onnxruntime-gpu` is required in practice for the GPU path; it is not pinned in either file.

---

## Environment variables

45 in total, documented in `../.env.example`. `IPC_SECRET` and `DASHBOARD_API_KEY` are **fatal** if
missing or left at the sample value — `main.py` hard-crashes at import, deliberately (SEC-01).
See the master README §3.6 for the grouped list.

---

## Gotchas specific to this directory

- **`main.py` decodes each JPEG once and shares it.** `GpuVisionEngine.last_frame_bgr` publishes the
  decode so the pipeline does not pay a second `cv2.imdecode` per frame.
- **Obtain ChromaDB collections via `RAGOrchestrator._get_collection()`.** Creating one bare
  re-arms ChromaDB's default embedder, which downloads a 79 MB ONNX model on the *first query* —
  so the first voice query on an offline device hangs indefinitely.
- **OpenCV 4 returns `HoughLinesP` as `(N,1,4)`, OpenCV 5 as `(N,4)`.** The common `lines[:, 0]`
  idiom yields scalar ints on 5.x. Use `perception._hough_segments()`.
- **Setting `VISION_SOURCE` alone does not start anything** (BUG-53). `from_env()` registers the
  sources; `vision_capture_loop()` is what calls `select()` → `start()` → `read()`. It runs
  automatically only for `phone_bridge`. Override with `VISION_CAPTURE_LOOP=1|0`.
- **Three phone-bridge faults are in the transport, not the decoders** (BUG-50/51/52), so a green
  unit suite says nothing about them: `ZMQ_CONFLATE` silently discards *every* multipart message;
  SUB subscriptions are **prefix** matches, so `b"frame"` also receives `framemeta`; and a session
  header published once is lost to ZMQ's slow joiner. Run `--replay` before believing this path works.
- **Session header key names are not what `PROTOCOL.md`'s prose implies** (BUG-56/57). The session
  id is `session.id`; the array sizes are `active_array_size` and
  `pre_correction_active_array_size`. Check `tests/fixtures/real_session_header.json` — a type-6
  packet captured from a real S23 FE — before trusting any key name.
- **`main.py:717`'s comment about `AUDIO_OUTPUT_TARGET` contradicts the code three lines later.**
  The default is `both`, not `laptop`.

---

## Upgrade notes

See **[`../../PROJECT_MASTER_README.md` §5](../../PROJECT_MASTER_README.md#part-5--upgrade-plan)**
for the full plan. The items that land in this directory, highest value first:

1. **ByteTrack second association pass** in `gpu_detector._associate` — the cheapest large win.
2. **Gyro-driven camera-motion compensation** — `vision_source.rotation_at()` already supplies the
   data; feed it into the tracker's predict step as a control input.
3. **TensorRT execution provider** — `ENABLE_TENSORRT` exists with nothing behind it.
4. **A metric-space EKF per track**, replacing the raw finite-difference velocity and the
   `MAX_SPEED_CAP_MPS` clip that papers over it.
5. **Open-vocabulary detection** (YOLO-World / YOLOE), which would make `depth_estimator.py` a
   cross-check rather than the only way to see a wall.
6. **Metric depth** (UniDepthV2 / Metric3Dv2), which deletes `calibrate()`, `scale_k`, `NEAR_RATIO`
   and the whole `depth_is_relative` caveat.
7. **openWakeWord + faster-whisper + Silero VAD**, replacing cloud ASR and RMS endpointing.
8. **Piper TTS with streaming synthesis**, replacing `pyttsx3` + `gTTS`.
