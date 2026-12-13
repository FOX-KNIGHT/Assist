# Feature Map — Working vs. Pending
**BlindAssistant — as of this pass**

Three tiers: **✅ working** (verified, not just present in source), **🔧 pending, pure code**
(no hardware purchase needed — you could do these tonight), **🔌 pending, needs hardware**
(code side is ready to receive real data, but there's a physical part missing).

## ✅ Working now
| Feature | Notes |
|---|---|
| Obstacle detection | HOG/Haar always-on; YOLO11s when the model file is present |
| Multi-object tracking | Hand-written Kalman filter (not Deep SORT — see TRD) |
| Time-to-collision + spatial audio alerts | Classical monocular geometry, not a learned depth model |
| Rust governance (SOS / throttle / privacy lockdown) | Fixed this review cycle — was structurally unreachable before, now genuinely wired |
| Emergency SOS, all 4 dispatch paths | All four now agree on the same contact-number variable |
| RAG / episodic memory | ChromaDB-backed; works with a lower-quality fallback embedding if `sentence-transformers` isn't installed |
| Multi-agent safety consensus vote | Fails closed (blocks the action) if no reasoning model is available — verified, not assumed |
| Indoor routing | Real graph search over `scenarios/indoor_layout.json` |
| ADL/appliance-hazard demo sequence | Mock-driven, intentionally — this is a demo aid, not a safety path |
| Caregiver dashboard: telemetry, honesty banner, live video | Already renders whatever comes in on `/ws/stream` — confirmed while building the phone-camera piece below |
| Privacy lockdown | Rust-triggered or user-triggered; disables cloud calls, forces face-blur |
| **Phone rear camera as live input** | **New this pass** — see below |

## 🔧 Pending, pure code — no hardware purchase needed
| Feature | What it takes |
|---|---|
| ~~Phone rear camera input~~ | ~~Done~~ — see below |
| Audible notice when YOLO permanently drops to HOG/Haar-only | A spoken alert in `HybridVisionEngine.cpp` when `m_yoloLoaded` flips to false — self-contained, good first task |
| Wire the "orphaned" Julia physics functions | `trailer-swing prediction`, `bounce trajectory`, `safest-grid-center`, `slipperiness estimation` are implemented in `kalman_physics.jl`/`social_force.jl` but never dispatched from `bridge.jl` — plumbing work, not new modeling |
| Multi-language TTS, fully wired | The routing/selection code exists (`/set_language`); quality depends on which TTS backend is installed, not on new code |
| VQA / "ask about the scene" | Code-complete; only blocked on whether you've downloaded the large LLM/VLM model files (`download_models.py` steps 3-5) |
| `requirements.txt` cleanup | Mechanical — a few imports don't match what's actually guarded/used |
| SAPI non-ASCII string fix (Windows TTS) | Low priority until non-English alert text is a real requirement |

## 🔌 Pending, needs physical hardware
| Feature | What's missing |
|---|---|
| Real GPS | Code parses real NMEA sentences already — currently fed by a simulator, needs a real GPS module (e.g. u-blox NEO-6M) |
| Real IMU / fall detection | Same story — accelerometer window logic is real, needs a real MPU6050 or similar |
| LiDAR | Bridge code exists, no sensor |
| EEG panic-spike SOS | Currently an honestly-labeled random-walk simulator; needs a real Muse-class headband and an LSL feed |
| Haptic belt | `trigger_haptic_motor()` currently just prints — needs a real BLE-connected vibration motor belt |
| Braille output | BLE GATT server stub exists, no physical display |
| On-device (Pi/Jetson) deployment | Software side is now genuinely ready (two blocking bugs fixed and rebuild-verified last pass) but never run on an actual board |
| Real battery telemetry | `psutil` battery reading is laptop-oriented and returns nothing useful on most single-board computers — needs a fuel-gauge IC |

---

## Phone rear camera — what changed and how to use it

Added a new route, `/mobile_camera`, to `main.py`. Your phone opens it in a browser — no app
install — and it streams your rear camera to the exact same `/ws/stream` endpoint
`physical_hardware_client.py` already used, so **nothing on the backend or dashboard had to
change.** The dashboard already renders whatever arrives there; confirmed by reading its
WebSocket handler directly, not assumed.

**To use it:**
1. Replace your `python_engine/main.py` with the updated one attached to this message (the only
   changes are one new import and the new route block — if you've made local edits, diff before
   overwriting).
2. Get your laptop's LAN IP: `ipconfig` on Windows, look for IPv4 Address under your active
   adapter (something like `192.168.1.42`).
3. On your phone, connect to the **same WiFi** as your laptop, then open:
   `http://<laptop-ip>:8000/mobile_camera?token=<your DASHBOARD_API_KEY>`
4. Tap **Start Streaming**, allow camera access.

**One real technical wrinkle:** phone browsers require a secure context (HTTPS) for camera
access — a plain `http://` address from another device won't be allowed to use the camera by
default. Two ways through this, pick based on your phone:

- **Android + Chrome (easiest):** on the phone, go to
  `chrome://flags/#unsafely-treat-insecure-origin-as-secure`, add
  `http://<laptop-ip>:8000` to the box, enable the flag, relaunch Chrome. This is a real,
  documented Chrome developer feature for exactly this LAN-testing scenario — fully local, no
  internet needed.
- **iPhone, or if that flag doesn't do it:** you need real HTTPS. Easiest local-only route is
  [mkcert](https://github.com/FiloSottile/mkcert) — installs a locally-trusted CA, then
  `mkcert <laptop-ip>` gives you a cert pair uvicorn can use
  (`uvicorn main:app --host 0.0.0.0 --port 8000 --ssl-keyfile=key.pem --ssl-certfile=cert.pem`).
  Ask me for the exact steps if you want to go this route — happy to walk through it.

Also worth knowing: Windows will likely prompt a firewall dialog the first time your phone
connects — allow it on the Private network profile.
