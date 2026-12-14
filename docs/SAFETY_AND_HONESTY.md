# Safety & Honesty Contracts

This repository enforces explicit engineering honesty rules across every sensor, AI model, and UI pane so degraded or absent data never masquerades as verified ground truth:

1. **No Fabricated Sensor Defaults:**
   - Unreported GNSS fields (heading, speed, accuracy) stay `None` / `"n/r"` (`gps_telemetry()` + `apps/caregiver`). Phone GNSS (`fix_type: "phone GNSS"`) never claims RTK precision.
   - Missing gyroscope blocks render `"no data from engine"` instead of zeroed rad/s values.
   - Phone thermal `NaN` sanitizes to `None` before telemetry serialization.
   - Phone battery is labeled `battery_source: "phone"` only when streamed from the handset; laptop fallback battery never masquerades as phone charge on caregiver panels.
2. **Depth Trustworthiness Tiers (`safety_contract.py` & `spatial_state.py`):**
   - `measured`: calibrated intrinsics + real object class height (never poisoned by `"carrot"` -> `"car"` substring matches).
   - `assumed`: calibrated intrinsics with table-fallback height (rendered hollow in the caregiver spatial scene and excluded from Depth Anything scale calibration).
   - `relative`: monocular Depth Anything signal only — rendered as a bearing rim wedge with no invented distance. Movement guidance commands (`turnLeft`, `moveForward`, `turnRight`) are blocked when nearby hazards rely solely on `depth_is_relative=True`.
3. **Hardware vs Software Verification ([`docs/feature_matrix.json`](feature_matrix.json)):**
   - `tests/test_feature_matrix.py` audits all 135 blueprint capabilities against real code files and runnable test nodes so absent hardware (mmWave, V2X, FLIR, stereo mic) or unbacked stubs remain tagged `MISSING` / `PARTIAL` unless genuinely connected.
4. **Offline VLM & Demo Guard:**
   - When `ENABLE_VLM=0` or `DEMO_MODE=false`, pill/currency queries return `[OFFLINE — VLM model not loaded]` rather than guessing medical dosages or bank notes. `DEMO_MODE=true` must never be active in real navigation.
5. **Authentication & Security:**
   - REST endpoints require `Authorization: Bearer <DASHBOARD_API_KEY>` (constant-time `hmac.compare_digest`); WebSockets validate tokens via `accept()` then `close(1008)` or Bearer header.
   - Both `orchestrator`, `face_recognition`, and `safety_governance` fail fast on startup if `IPC_SECRET` is unset or equals `"default_secret"`.
   - `apps/caregiver` defaults to Read-Only steering (`EMERGENCY STOP` remains unobstructed across both views), disables `android:allowBackup`, enables scoped R8 proguard rules, and falls back to an offline metric coordinate grid when map tiles are unavailable.

