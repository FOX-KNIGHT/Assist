# `.github/workflows/` — CI

One file, `ci.yml`, named **Assistive Navigation CI/CD**.

| Job | Runner | What it verifies |
|---|---|---|
| `build-cpp-linux` | `ubuntu-latest` | Builds `native/vision_core` via CMake + OpenCV, runs `BlindAssistant_Headless --verify`, imports `blind_vision` |
| `build-cpp-macos` | `macos-latest` | Builds `native/vision_core` (with `-DREQUIRE_PYBIND11=ON`), runs `--verify`, imports `blind_vision`, runs Rust `clippy` + `cargo test` |
| `build-cpp-windows` | `windows-latest` | Builds `native/vision_core` (including `blind_vision.pyd` import check), runs `BlindAssistant_Verify.exe`, runs Rust `clippy` + `cargo test` |
| `build-apple-apps` | `macos-latest` | Builds `apps/sensor_bridge` iOS (`--no-codesign`), runs `RunnerTests` / Swift wire protocol tests, builds `apps/caregiver` macOS release + iOS (`--no-codesign`) |
| `build-caregiver-windows` | `windows-latest` | Builds `apps/caregiver` Windows desktop release |
| `test-contracts-and-python` | `ubuntu-latest` | Checks `generate_contracts.py --check`, verifies `slab` KEMAR HRTF, runs `services/orchestrator` pytest suite, runs `tools/audio_loopback_check.py --self-test` |
| `test-rust` | `ubuntu-latest` | `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`, `cargo test` |
| `test-julia` | `ubuntu-latest` | Runs `julia --project=. test_physics.jl` in `services/julia_physics` |
| `test-console-ui` | `ubuntu-latest` | `npm ci`, `npx tsc -b`, `npm run lint`, `npm test` (Vitest), `npm run build` |
| `test-caregiver-app` | `ubuntu-latest` | `flutter analyze`, `flutter test`, `flutter build web --release --base-href=/admin/`, `flutter build apk --release` |
| `test-sensor-bridge` | `ubuntu-latest` | Python pytest, `flutter analyze`, `flutter test`, Android release APK, Kotlin `testDebugUnitTest` |
| `test-face-service` | `ubuntu-latest` | Compiles and runs pytest in `services/face_recognition` |

## Local equivalents

```bash
python packages/contracts/generate_contracts.py --check
cd native/safety_governance && cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo test
cd services/orchestrator && pytest tests/ test_phase1.py test_phase0_websocket.py -q
cd services/face_recognition && pytest -q tests/
cd services/julia_physics && julia --project=. test_physics.jl
cd apps/console && npm ci && npx tsc -b && npm run lint && npm test && npm run build
cd apps/caregiver && flutter analyze && flutter test && flutter build web --release --base-href=/admin/
cd apps/sensor_bridge && flutter analyze && flutter test && pytest tests/ -q
```
