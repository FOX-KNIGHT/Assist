# Assistive Navigation System — combined checkout

Two sibling repositories under one parent, plus the artifacts built from them.

**Start here: [`PROJECT_MASTER_README.md`](PROJECT_MASTER_README.md)** — the whole system in one
document: every folder, model, agent, algorithm and function, what state each is in, and the full
upgrade plan (what to replace YOLO11s with, what to replace the Kalman trackers with, and so on).

---

## What is in this directory

| Path | What it is | Its README |
|---|---|---|
| `Brand_New_Day-main/` | The engine. Five processes in five languages: Python orchestrator, Rust governance daemon, Julia physics service, C++ vision core, React dashboard. Plus models, tools, docs and CI. | [README](Brand_New_Day-main/README.md) |
| `blind app/` | The Android sensor bridge — Flutter control shell over a Kotlin capture stack. Streams camera, IMU, GPS, barometer, audio and device state to the laptop, and plays guidance audio back. **Owns `PROTOCOL.md`, which is authoritative.** | [README](blind%20app/README.md) |
| `admin_app/` | The caregiver app — Flutter, Android + web from one codebase. Read-only 3D map, fix age, spatial view. | [README](admin_app/README.md) |
| `graphify-out/` | A knowledge-graph index of the whole corpus (3008 nodes, 4857 edges, 254 communities). | [README](graphify-out/README.md) |
| `BlindAssistantAdmin.apk` | Built release APK of `admin_app/` (85 MB). | — |
| `fake_gps.log` | Output from `Brand_New_Day-main/tools/fake_gps_publisher.py`, kept as a sample. | — |
| `../viewer_smoke.png` | Smoke-test screenshot from `tools/detection_viewer.py`, in the parent directory. | — |

`blind app/` is deliberately **not vendored** into `Brand_New_Day-main/`. Its `PROTOCOL.md`,
`LATENCY.md` and `INTEGRATION.md` are the authoritative specifications, and a vendored copy is one
that goes stale. `python_engine/bridges/phone_bridge_process.py` resolves `../blind app/receiver.py`
from this layout with no configuration; `PHONE_BRIDGE_REPO` is only needed if you move it.

---

## In one paragraph

A worn Android phone streams its sensors over USB to a laptop. The laptop runs YOLO11s on CUDA and
Depth Anything V2, estimates obstacle distance from a single lens using the phone's factory camera
intrinsics, ranks obstacles by time-to-collision, and speaks one short sentence — a direction, then
a name, **never a number** — back into the user's ear on a second, independent channel. An
independent Rust process watches the whole thing and can raise an SOS. A caregiver watches the
person's position on a 3D map in a read-only app, and is told how old that position is.

---

## Quick start

```powershell
cd Brand_New_Day-main
copy .env.example .env      # set IPC_SECRET and DASHBOARD_API_KEY — the system refuses to start otherwise
Setup-Dependencies.bat      # once  (note: has never been run end to end — see the master README §4.3)
Boot-System.bat             # every time
```

| What | Where |
|---|---|
| Engineer dashboard | http://localhost:3000 — **check the port**, vite silently moves to 3001 |
| Caregiver web panel | http://&lt;laptop-LAN-IP&gt;:8000/admin |
| Caregiver Android app | `admin_app/build/app/outputs/flutter-apk/app-release.apk` |

**Phone, wired:** `adb forward tcp:9100 tcp:9000` and `adb forward tcp:9101 tcp:9001`, then **start
capture in the app** — the phone binds its ports with the capture session, not with the app merely
being open.

---

## Documentation map

| Question | File |
|---|---|
| **Everything, in one place** | [`PROJECT_MASTER_README.md`](PROJECT_MASTER_README.md) |
| How do I run it | `Brand_New_Day-main/SETUP_GUIDE_1.md` |
| What actually works, per feature | `Brand_New_Day-main/docs/FEATURE_VERIFICATION_REPORT.md` |
| Working notes, gotchas, finding tags | `Brand_New_Day-main/CLAUDE.md` |
| The presentation narrative | `Brand_New_Day-main/PROJECT_OVERVIEW.md` |
| The wire format, byte-exact | `blind app/PROTOCOL.md` |
| What the latency numbers mean | `blind app/LATENCY.md`, `Brand_New_Day-main/docs/LATENCY_BUDGET.md` |
| How the phone connects to the engine | `blind app/INTEGRATION.md` |
| Deep technical narrative | `Brand_New_Day-main/TECHNICAL_DOSSIER.md` |

---

## Repository state

The inner `Brand_New_Day-main` git repository **has no commits yet** — files are staged on `main`.
There is no history to bisect and no remote. Treat every file as current working state.
