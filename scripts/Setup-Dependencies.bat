@echo off
setlocal EnableDelayedExpansion
REM ==============================================================================================
REM  Setup-Dependencies.bat  --  one-shot dependency install for a fresh clone.
REM
REM  Run this ONCE after cloning, then Boot-System.bat to start the system.
REM
REM  It is deliberately SAFE TO RE-RUN: every step checks before it acts, so a second run is a
REM  health check rather than a reinstall. Nothing here is destructive and nothing overwrites a
REM  .env you have already edited.
REM
REM  What it does NOT do: install the toolchains themselves (Python, Rust, Julia, Node, Flutter,
REM  MSVC). Those are large, they want to be on your PATH, and silently installing a compiler
REM  behind someone's back is not a thing a setup script should do. It CHECKS for each one and
REM  tells you exactly what is missing and where to get it.
REM ==============================================================================================

for %%I in ("%~dp0..") do set "ROOT=%%~fI\"
set "MISSING="
set "WARN="

echo.
echo ==========================================================================================
echo  BLIND ASSISTANT  --  dependency setup
echo ==========================================================================================
echo.
echo  [1/7] Checking toolchains...
echo.

REM ------------------------------------------------------------------ toolchain checks
call :check_tool python  "Python 3.11+"          "https://python.org"
call :check_tool cargo   "Rust (rustup)"         "https://rustup.rs"
call :check_tool julia   "Julia"                 "https://julialang.org/downloads/"
call :check_tool npm     "Node.js LTS"           "https://nodejs.org"

REM Flutter is only needed for the caregiver app (apps\caregiver\). The engine runs without it.
REM missing Flutter is a warning rather than a blocker.
where flutter >nul 2>&1
if errorlevel 1 (
    echo      [ -- ] Flutter        not found. Only needed to build the guardian admin app.
    echo             Get it: https://docs.flutter.dev/get-started/install/windows
    set "WARN=1"
) else (
    echo      [ ok ] Flutter
)

REM uv drives the Python venv in this repo (see docs\SETUP.md). pip is the fallback.
where uv >nul 2>&1
if errorlevel 1 (
    echo      [ -- ] uv             not found; will fall back to pip.
    echo             Get it: https://docs.astral.sh/uv/  ^(recommended - this repo uses it^)
    set "USE_UV="
) else (
    echo      [ ok ] uv
    set "USE_UV=1"
)

if defined MISSING (
    echo.
    echo  ---------------------------------------------------------------------------------------
    echo   STOPPING: a required toolchain is missing. Install the items marked MISSING above,
    echo   reopen this terminal so PATH refreshes, and run this script again.
    echo  ---------------------------------------------------------------------------------------
    echo.
    pause
    exit /b 1
)

REM ------------------------------------------------------------------ .env
echo.
echo  [2/7] Environment file...
echo.
if exist "%ROOT%.env" (
    echo      [ ok ] .env exists ^(left untouched^)
) else (
    if exist "%ROOT%.env.example" (
        copy /y "%ROOT%.env.example" "%ROOT%.env" >nul
        echo      [ ok ] Created .env from .env.example
    ) else (
        echo      [FAIL] Neither .env nor .env.example found.
        set "WARN=1"
    )
)

REM Both secrets are fatal at runtime if unset or left at the example value: main.py refuses to
REM import without IPC_SECRET, Rust exits 1, and the admin panel/app cannot authenticate without
REM DASHBOARD_API_KEY. Better to say so now than at boot.
findstr /r /b /c:"IPC_SECRET=" "%ROOT%.env" 2>nul | findstr /r /v /c:"^IPC_SECRET=$" | findstr /v /c:"IPC_SECRET=default_secret" >nul 2>&1
if errorlevel 1 (
    echo      [WARN] IPC_SECRET is unset or still 'default_secret'.
    echo             The Rust governance daemon refuses to start and main.py will not import.
    echo             Edit .env and set it to any long random string.
    set "WARN=1"
)
findstr /r /b /c:"DASHBOARD_API_KEY=" "%ROOT%.env" 2>nul | findstr /r /v /c:"^DASHBOARD_API_KEY=$" | findstr /v /c:"DASHBOARD_API_KEY=your_dashboard_api_key_here" >nul 2>&1
if errorlevel 1 (
    echo      [WARN] DASHBOARD_API_KEY is unset or placeholder.
    echo             The dashboard, /admin panel and the guardian app all authenticate with it.
    set "WARN=1"
)

REM ------------------------------------------------------------------ Python
echo.
echo  [3/7] Python dependencies  ^(this is the long one^)...
echo.
pushd "%ROOT%services\orchestrator"
if defined USE_UV (
    if not exist ".venv" (
        echo      Creating .venv with uv...
        uv venv
    )
    echo      Installing requirements.txt ^(includes the GPU wheels - see below^)...
    set "VIRTUAL_ENV=.venv"
    uv pip install -r requirements.txt
    if errorlevel 1 ( echo      [FAIL] requirements.txt install failed. & set "WARN=1" )
    where nvidia-smi >nul 2>&1
    if not errorlevel 1 (
        echo      Installing CUDA 12 ONNX Runtime wheels ^(requirements-cuda.txt^)...
        uv pip install -r requirements-cuda.txt
        if errorlevel 1 ( echo      [WARN] CUDA ORT wheel install failed. & set "WARN=1" )
    )
    echo      Installing requirements-optional.txt ^(VLM, mic, ultralytics^)...
    uv pip install -r requirements-optional.txt
    if errorlevel 1 ( echo      [WARN] optional deps failed; the core loop still runs. & set "WARN=1" )
) else (
    if not exist ".venv" python -m venv .venv
    call .venv\Scripts\activate.bat
    python -m pip install --upgrade pip >nul 2>&1
    pip install -r requirements.txt
    if errorlevel 1 ( echo      [FAIL] requirements.txt install failed. & set "WARN=1" )
    where nvidia-smi >nul 2>&1
    if not errorlevel 1 (
        pip install -r requirements-cuda.txt
        if errorlevel 1 ( echo      [WARN] CUDA ORT wheel install failed. & set "WARN=1" )
    )
    pip install -r requirements-optional.txt
    if errorlevel 1 ( echo      [WARN] optional deps failed; the core loop still runs. & set "WARN=1" )
)
popd

echo      Checking shared C++/Python safety contracts...
"%ROOT%services\orchestrator\.venv\Scripts\python.exe" "%ROOT%packages\contracts\generate_contracts.py" --check
if errorlevel 1 ( echo      [WARN] Contract check failed! & set "WARN=1" )

REM ------------------------------------------------------------------ Node / Julia
echo.
echo  [4/7] Dashboard ^(Node^) and physics ^(Julia^) dependencies...
echo.
pushd "%ROOT%apps\console"
if exist "node_modules" (
    echo      [ ok ] node_modules present ^(run 'npm install' yourself to refresh^)
) else (
    npm install
    if errorlevel 1 ( echo      [WARN] npm install failed; the dashboard is optional. & set "WARN=1" )
)
popd

echo      Installing Julia packages ^(ZMQ, JSON^)...
julia -e "using Pkg; Pkg.add([\"ZMQ\", \"JSON\"])" 2>nul
if errorlevel 1 ( echo      [WARN] Julia package install failed; physics will time out. & set "WARN=1" )

REM ------------------------------------------------------------------ Flutter admin app
echo.
echo  [5/7] Guardian admin app ^(Flutter^)...
echo.
where flutter >nul 2>&1
if errorlevel 1 (
    echo      [skip] Flutter not installed - skipping the admin app.
) else (
    if exist "%ROOT%apps\caregiver\pubspec.yaml" (
        pushd "%ROOT%apps\caregiver"
        flutter pub get
        if errorlevel 1 ( echo      [WARN] flutter pub get failed. & set "WARN=1" )
        popd
        echo      [ ok ] Build it with:  cd apps\caregiver ^&^& flutter build apk --release
    ) else (
        echo      [WARN] apps\caregiver\ not found.
        set "WARN=1"
    )
)

REM ------------------------------------------------------------------ Models
echo.
echo  [6/7] Model weights  ^(~9 GB on a first run - skips whatever you already have^)...
echo.
pushd "%ROOT%"
if defined USE_UV (
    pushd "%ROOT%services\orchestrator" & set "VIRTUAL_ENV=.venv" & uv run python "%ROOT%scripts\download_models.py" & popd
) else (
    "%ROOT%services\orchestrator\.venv\Scripts\python.exe" "%ROOT%scripts\download_models.py"
)
if errorlevel 1 ( echo      [WARN] Model download reported a problem; re-run to resume. & set "WARN=1" )
popd

REM ------------------------------------------------------------------ GPU check
echo.
echo  [7/7] GPU acceleration...
echo.
where nvidia-smi >nul 2>&1
if errorlevel 1 (
    echo      [ -- ] No NVIDIA GPU detected. Set VISION_BACKEND=auto in .env to use the C++ core
    echo             ^(or VISION_BACKEND=gpu for ONNX Runtime CPU/DirectML; see docs\SETUP.md^).
) else (
    for /f "tokens=*" %%g in ('nvidia-smi --query-gpu^=name --format^=csv^,noheader 2^>nul') do (
        echo      [ ok ] %%g
    )
    echo      VISION_BACKEND=gpu in .env uses it. The CUDA wheel versions are pinned in
    echo      services\orchestrator\requirements.txt and requirements-cuda.txt.
)

REM ------------------------------------------------------------------ summary
echo.
echo ==========================================================================================
if defined WARN (
    echo  DONE, WITH WARNINGS. Read the [WARN] lines above - the system may still boot, but
    echo  something above will degrade. None of them is silently ignored at runtime.
) else (
    echo  DONE. Everything installed cleanly.
)
echo ==========================================================================================
echo.
echo  Next:
echo    1. Edit .env    - IPC_SECRET and DASHBOARD_API_KEY must be set to real values.
echo    2. Boot-System.bat
echo    3. Dashboard    http://localhost:3000
echo       Admin panel  http://^<this-machine's-LAN-IP^>:8000/admin
echo.
echo  No phone? Test the location path with a synthetic one:
echo       python tools\fake_gps_publisher.py
echo.
pause
exit /b 0

REM ==============================================================================================
:check_tool
where %1 >nul 2>&1
if errorlevel 1 (
    echo      [MISSING] %~2
    echo                Get it: %~3
    set "MISSING=1"
) else (
    echo      [ ok ] %~2
)
exit /b 0
