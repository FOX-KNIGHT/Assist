# Verification & Testing Guide

Run suites independently per tier from the repository root:

## 1. Shared Safety Contracts
```bash
services/orchestrator/.venv/bin/python packages/contracts/generate_contracts.py --check
```

## 2. Python Orchestrator Suite
```bash
cd services/orchestrator
IPC_SECRET=test_secret_nondefault DASHBOARD_API_KEY=test_dash_key \
  .venv/bin/python -m pytest -q
```
Includes unit, RAG, routing, guidance, audio preemption, face consent, feature-matrix honesty, and phase regression tests.

## 3. Rust Safety Governance
```bash
cd native/safety_governance
cargo clippy --all-targets -- -D warnings
cargo test
```

## 4. Operator Console UI (React + TypeScript)
```bash
cd apps/console
npx tsc -b && npm run lint && npm test && npm run build
```

## 5. Android Sensor Bridge Python Harness
```bash
cd apps/sensor_bridge
../../services/orchestrator/.venv/bin/python -m pytest -q tests/ -k "not TestSocketSource"
```
*(Run without `-k "not TestSocketSource"` when running outside restricted sandboxes that allow binding loopback TCP `:9000`/`:9001`.)*

## 6. Caregiver App (Flutter)
```bash
cd apps/caregiver
flutter pub get && flutter analyze && flutter test
```

## 7. Face Sidecar Syntax Check
```bash
cd services/face_recognition
python3 -m py_compile service.py gallery.py embedder.py
```

