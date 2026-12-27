@echo off
:: BlindAssistant — Face Recognition Sidecar
:: Runs in its own uv-managed venv (Python 3.13, isolated from python_engine).
:: First run: uv sync  (downloads buffalo_s ~125 MB on first recognize call)
::
:: This service MUST stay in a separate venv and process: its insightface / onnxruntime /
:: numpy>=2.5 / opencv-python>=5 pins conflict with python_engine's ABI. See pyproject.toml.
::
:: Boot-System.bat launches this automatically when FACE_REC_ENABLED is set in .env
:: (step [2b], redirected to logs\face_recognition.log). Run this script directly when you
:: want the sidecar on its own, with its output in front of you.

setlocal
cd /d "%~dp0"

:: Consistent with the BOOT-04 treatment in Boot-System.bat: name the missing tool rather
:: than emitting cmd's "'uv' is not recognized" into a redirected log nobody reads.
where uv >nul 2>&1
if errorlevel 1 (
    echo [FACE_SVC] [FAIL] uv not found on PATH.
    echo            This sidecar is uv-managed on purpose — it needs Python 3.13 and a
    echo            dependency set that must not be installed into python_engine's venv.
    echo            Install uv: https://docs.astral.sh/uv/getting-started/installation/
    exit /b 1
)

:: service.py calls load_dotenv(), which walks up and finds the repo-root .env, so
:: IPC_SECRET and FACE_GALLERY_PATH resolve without this script exporting anything.
if not exist "%~dp0..\..\.env" (
    echo [FACE_SVC] [warn] No .env at the repo root. service.py will ABORT on startup
    echo            if IPC_SECRET is unset or insecure.
)

if not defined FACE_REC_HOST set "FACE_REC_HOST=127.0.0.1"
if not defined FACE_REC_PORT set "FACE_REC_PORT=8001"
echo [FACE_SVC] Starting face recognition sidecar on %FACE_REC_HOST%:%FACE_REC_PORT%...
echo [FACE_SVC] First run in a fresh checkout needs `uv sync` here first.
uv run uvicorn service:app --host %FACE_REC_HOST% --port %FACE_REC_PORT%
if errorlevel 1 (
    echo.
    echo [FACE_SVC] [FAIL] Service exited non-zero. If this was a missing-dependency error,
    echo            run `uv sync` in this directory and try again.
    exit /b 1
)
endlocal
