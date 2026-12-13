# `BlindAssistant/` — the C++ vision core

The original fast-reflex tier: camera ingest, hybrid YOLO + MOG2 detection, 7-state Kalman
tracking, monocular kinematics, an egocentric occupancy grid, and Windows SAPI voice guidance.

**Read this first: in the current system, this is not the default detection path.**
`python_engine/gpu_detector.py` is a CUDA reimplementation of this directory's *contract* and is
what actually runs, because this path is CPU-only regardless — `HybridVisionEngine.cpp:149-150` and
`:243-244` pin `DNN_BACKEND_OPENCV` / `DNN_TARGET_CPU`, and the CUDA branch at `:225` is unreachable
with a pip-installed OpenCV (`cv2.cuda.getCudaEnabledDeviceCount()` returns 0). The C++ tier remains
the reference for every constant and formula, and the alternative CPU path when
`VISION_BACKEND=auto` selects it.

---

## Files

| File | Size | What it is |
|---|---|---|
| **`HybridVisionEngine.h/.cpp`** | 33 KB | Detection. `DetectFrame(frame, enableMOG2Motion)` returns `HybridDetection{bbox, label, confidence, isUnknownHazard}`. Holds the DNN net, a MOG2 background subtractor, a HOG people detector, a Haar cascade, an IoU track map, and optical-flow state. `RunYoloOnRegion()` is the single tensor-decode site, shared by the motion-crop caller and the periodic full-frame scan. |
| **`KalmanTracker.h/.cpp`** | 12 KB | Tracking. A genuine 7-state linear KF (`[cx, cy, area, aspect, vx, vy, v_area]`, 4-D measurement) plus sorted-greedy IoU association. Also owns `ThreatLevel` and `EvaluateThreat()` — the thresholds the whole system uses. |
| **`KinematicsEngine.h/.cpp`** | 6 KB | `EstimateMonocularHeuristicKinematics()` — pinhole depth from assumed real-world heights, lateral offset, velocity, TTC. `KinematicState` now has default member initialisers; it previously had none, and `KalmanTracker.cpp:187` read it uninitialised (harmless only because Step 4 happened to overwrite it in time). |
| **`OccupancyGrid.h/.cpp`** | 7 KB | Egocentric corridor evaluation. `EvaluateCorridors()` → `CorridorZoneStatus{left/center/rightOccupied, closestCenterDepthMeters, recommendedSteps, approachingSpeedMps, threatLevel, recommendedCommand, voicePrompt}` and `NavigationCommand{CLEAR_CORRIDOR, MOVE_LEFT, MOVE_RIGHT, STOP_IMMEDIATE, CAUTION_SLOW}`. Steps are computed at 0.45 m per human step. |
| **`VoiceGuidance.h/.cpp`** | 15 KB | Windows SAPI 5 speech plus a `waveOut` sonar pulse. `AlertPriority{ROUTINE, WARNING, CRITICAL_EMERGENCY}`; a lower priority cannot interrupt one in progress, only `CRITICAL_EMERGENCY` purges the queue, and an identical instruction has a 10 s cooldown. |
| **`VerifyPipeline.h/.cpp`** | 13 KB | `RunComprehensiveQA()` → precision / recall / F1 / safety assertions. Run headless with `BlindAssistant.exe --verify`; the exit code is the gate. |
| **`SafetyConstants.h`** | 4 KB | **The single home for tunable constants.** Put new ones here. |
| `BlindAssistant_VC.cpp` | 28 KB | The Windows GUI application (`wWinMain`). Owns its own camera loop and broadcasts to UDP :5558. |
| `BlindAssistant_Headless.cpp` | 6 KB | The Linux/Raspberry Pi/Jetson entry point. Builds and runs against real OpenCV — this is a genuine portable path, not a sketch. |
| `blind_vision.cpp` | 7 KB | The pybind11 module. `BlindVisionWrapper::process_frame(jpeg_bytes, dt) -> (list[dict], jpeg_bytes)`. **Always blurs faces**, regardless of privacy mode. |
| `CMakeLists.txt` | — | Builds `BlindAssistant` (Windows, links `winmm ole32 oleaut32`), `BlindAssistant_Headless` (Linux, links `pthread`), and `blind_vision` if pybind11 is found. |
| `BlindAssistant.vcxproj` | — | The MSVC project referenced by `../BlindAssistant.sln`. |
| `models/` | 38 MB | `yolo11s.onnx` (real, 37,954,621 B) and `haarcascade_frontalface_default.xml`. See the ASSET note below. |

---

## The constants everything else copies

`SafetyConstants.h`, in full:

| Constant | Value | Meaning |
|---|---|---|
| `DEFAULT_FOCAL_LENGTH_PX` | 520.0 | Fallback only. The S23 FE's real value rescaled to 640×480 is **450.76** — using 520 overstates every distance by ~15 %, enough to drop a 2.0 m hazard below the 2.2 m MEDIUM threshold. |
| `DEFAULT_FRAME_WIDTH` | 640.0 | |
| `MOG2_THRESHOLD` | 128.0 | Background subtraction |
| `HOG_SVM_THRESHOLD` | 1.35 | Fallback people detector |
| `YOLO_CONFIDENCE_THRESHOLD` | 0.50 | Overridable in Python via `YOLO_CONF_THRESHOLD` |
| `YOLO_NMS_IOU_THRESHOLD` | 0.45 | |
| `FULL_FRAME_SAFETY_SCAN_INTERVAL_FRAMES` | 45 | ~1.5 s at 30 fps. See below. |
| `MAX_MISSED_FRAMES` | 5 | Track coasting budget |
| `IOU_THRESHOLD` | 0.25 | Association gate |
| `MIN_HITS_TO_CONFIRM` | 2 | A track must be matched on a *second* frame before anything downstream treats it as real |
| `MAX_SPEED_CAP_MPS` | 25.0 | Or Julia gets handed a 900 m/s pedestrian |
| `SPEED_OF_SOUND_MPS` | 343.0 | Acoustic ranging |

**Threat thresholds** (`KalmanTracker::EvaluateThreat`, reproduced verbatim in
`gpu_detector.evaluate_threat`):

```
CRITICAL  if ttc <= 1.5 && |lateralX| <= 0.6
HIGH      if ttc <= 3.0 && |lateralX| <= 0.85
MEDIUM    if depthZ <= 2.2 && |lateralX| <= 0.75
LOW       otherwise
```

`ThreatLevel` is `LOW=0, MEDIUM=1, HIGH=2, CRITICAL=3`. `main.py` tests `hazard_level >= 3`, i.e.
CRITICAL only — getting this scale wrong by one silently changes how much traffic reaches the Julia
physics dispatch.

**Assumed-height table** (`KinematicsEngine::EstimateDynamicMass` and its height counterpart) uses
`find(...) != npos`, i.e. **substring** matching, not equality. That is not incidental: "motorbike"
matches the "bike" arm, and the Indic adapter's "two-wheeler" matches nothing and takes the 1.5 m
default. `gpu_detector.py` reproduces `find` rather than equality so the two engines agree on labels
the adapter invents.

---

## Two design details worth knowing

**The full-frame safety-net scan.** MOG2 (history 500 frames, ~16 s at 30 fps) only flags *moving*
foreground, and the production call sites always pass `enableMOG2Motion = true`. A stationary
hazard present since before the background model converged — a pole, a parked car, a closed door —
never registers as motion again, and the HOG/Haar fallback in `DetectFrame` is never reached. So
every 45 frames a full-frame (not motion-cropped) YOLO pass runs as a bounded-cost safety net.

**`MIN_HITS_TO_CONFIRM` filters only the *output*.** Internally, every track — confirmed or not —
keeps getting predicted and corrected every frame, so a real object loses no continuity while
waiting to confirm. Only the copy handed to `OccupancyGrid`, the pybind output and UDP telemetry is
filtered. Cost: one extra frame (~33 ms at 30 fps) before a brand-new object can trigger an alert.

---

## Building

```powershell
# Windows GUI app + the QA verifier
msbuild ..\BlindAssistant.sln /p:Configuration=Release /p:Platform=x64
BlindAssistant.exe --verify

# The pybind11 module Python imports
..\build_ext.bat
```

`build_ext.bat` derives `BLIND_ASSISTANT_SOURCE_DIR` / `OPENCV_INCLUDE_DIR` / `OPENCV_LIB_DIR` from
its own location, checks them before invoking MSVC, and builds with the same interpreter the
orchestrator runs on — a `.pyd` is ABI-locked to its build interpreter.

Linux:

```bash
cmake -B build && cmake --build build      # -> BlindAssistant_Headless and blind_vision.so
```

---

## Known issues

1. **`BlindAssistant.exe --verify` exits 1.** `RunComprehensiveQA` measures ~51.03 % tracking
   precision against a 95 % F1 gate in `VerifyPipeline.cpp:160`. `MIN_HITS_TO_CONFIRM = 2` moved it
   only from 50.00 % — the synthetic clutter recurs every 5 frames and drifts predictably enough to
   re-match its own Kalman prediction, clearing any min-hits bar exactly as a real object would.
   min-hits filters one-off spurious detections, not recurring patterned clutter. **Do not lower the
   gate.** *(The binary is not built in this checkout, so the current source's exit code is
   unverified.)*
2. **YOLO and HOG/Haar are mutually exclusive branches, never layered.** If YOLO's `forward()`
   throws once, `m_yoloLoaded` is set false *permanently* and the session silently runs HOG/Haar
   only — a large capability loss with no announcement. **This is the main ARM porting hazard.**
3. **Privacy blur is inconsistent between the two callers.** `blind_vision.cpp` (pybind,
   `/ws/stream`) blurs faces *always*; `BlindAssistant_VC.cpp` (standalone exe, UDP :5558) blurs
   only when `m_privacyMode` is on. Same classes, different callers. TRD debt #7.
4. **`DNN_TARGET_NPU` is selected on Windows and stock OpenCV rejects it** — but only inside
   `forward()`, via `validateBackendAndTarget`, so the try/catch around `setPreferableTarget`
   catches nothing. `HybridVisionEngine` now probes the pairing with a real forward pass at load and
   falls back to CPU, announcing it. YOLO only runs at all because of that probe.
5. **The ONNX must be exported at 416, not 640** (BUG-64). `HybridVisionEngine.cpp:264` feeds a
   416×416 blob; YOLO11's attention block bakes a fixed Reshape for the export resolution, so a
   640-export throws `computeShapeByReshapeMask` on the first frame — *after* printing "Successfully
   loaded" — and the engine drops to HOG/Haar for the session.
6. **`camera_intrinsics.yml` is missing**, so this path uses a generic focal length. Run
   `python_engine/calibrate_camera.py` with a chessboard.
7. **ASSET-01 — Python and C++ resolve `models/` differently.** `model_paths.py` sets
   `MODELS_DIR = <repo_root>/models`. `GetModelsDir()` in `HybridVisionEngine.cpp:52` walks up from
   the *loaded module's* directory, so `BlindAssistant/x64/Release/BlindAssistant.exe` finds
   `BlindAssistant/models` first, while `blind_vision.pyd` in `python_engine/` finds
   `<repo_root>/models`. **Both copies in this checkout are the real 37,954,621-byte model**, so the
   split does not currently bite — but never treat the presence of a file named `yolo11s.onnx` as
   evidence a model is installed. Check the size.
8. **A built `.pyd` still will not import without `os.add_dll_directory`** (BUG-62). Python 3.8+
   ignores `PATH` for an extension's DLL dependencies. Handled at the top of `main.py` at module
   scope. The variable is `OPENCV_DLL_DIR`, and `_has_opencv_dll()` requires the directory to
   actually *contain* an `opencv_world*.dll` rather than merely exist.

---

## Upgrade notes

See [`../../PROJECT_MASTER_README.md` §5.1–5.2](../../PROJECT_MASTER_README.md#part-5--upgrade-plan)
for the full plan. Specific to this directory:

- **Decide whether this tier still earns its place.** Two vision implementations that must be kept
  numerically identical is a standing maintenance cost, and today changing `SafetyConstants.h` does
  nothing to the Python path that actually runs. Either make this the ARM/edge deployment target
  (where `BlindAssistant_Headless` and the Linux CMake path already work) and delete the Python
  detector, or keep the Python path and reduce this to the pybind module plus the QA harness.
- **Fix the tracker properly, then re-gate.** ByteTrack's second association pass, Hungarian
  assignment, NSA-Kalman noise scaling, and gyro-based camera-motion compensation — in that order.
  Then measure HOTA/IDF1 on real annotated recordings instead of synthetic recurring clutter, which
  is why "fixing" `--verify` moved the number by one percentage point.
- **Move the Kalman filter into metric space** — state `[X, Y, Z, Vx, Vy, Vz]` with the pinhole
  projection as the measurement model. Filtering pixels and then finite-differencing depth is the
  root cause that `MAX_SPEED_CAP_MPS` exists to suppress.
- **Make the YOLO→HOG fallback announce itself and be recoverable**, rather than latching false for
  the session.
- **Unify the privacy behaviour** across both callers.
