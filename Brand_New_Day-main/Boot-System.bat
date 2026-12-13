@echo off
setlocal
echo ========================================================
echo BLIND Assistive Navigation Engine - Boot Sequence Initiated
echo Topology: laptop = monitoring station, phone = vision input
echo ========================================================
echo.

REM Deep-scan/feature-request addition: everything below now redirects each background
REM process's console output to its own file under logs\, which python_engine\main.py's
REM SystemLogHub tails and streams to the dashboard at :3000 as a unified, color-coded log
REM view. The per-process windows below still open (so you can see a process die if
REM something goes wrong) but their output goes to the log file, not the window itself --
REM the dashboard is the intended place to read what's happening now. To watch one
REM process's raw output directly instead: `powershell Get-Content -Wait logs\rust.log`
REM (or julia.log / phone_bridge.log) in any terminal.
if not exist logs mkdir logs

REM ============================================================================
REM [0/5] PREFLIGHT.  Nothing below this block existed, and its absence was three
REM       silent boot failures at once -- every one of which left a window open that
REM       looked like a running process.
REM ============================================================================

REM ---------------------------------------------------------------------------
REM BOOT-01. Load .env into THIS batch session's environment so every child process
REM inherits it.
REM
REM This is the single most consequential line in the file. `rust_governance` has NO
REM dotenv dependency -- Cargo.toml declares serde/serde_json/tokio/reqwest and nothing
REM else, and no source file reads a .env -- so it only ever sees variables that are
REM already in the process environment. Nothing put them there. Its SEC-05 startup guard
REM therefore fired on every single boot:
REM
REM     CRITICAL: IPC_SECRET environment variable is missing or insecure. Refusing to start.
REM     error: process didn't exit successfully: `target\debug\rust_governance.exe` (exit code: 1)
REM
REM That is exactly what logs\rust.log contained. The consequence is not "one window
REM closes": main.py opens its :9000 heartbeat connection during startup, so with Rust
REM dead the entire safety-governance tier -- watchdog, SOS dispatch, energy management,
REM black box -- was absent from every documented boot, while the four other processes
REM came up healthy and the dashboard reported a running system.
REM
REM `eol=#` skips the comment lines; `tokens=1,* delims==` splits on the FIRST `=` only,
REM so values containing `=` survive intact. An empty value (`FACE_REC_ENABLED=`)
REM correctly leaves the variable undefined, which is what `if defined` below wants.
if not exist "%~dp0.env" (
    echo [FAIL] No .env found at %~dp0.env
    echo        Copy .env.example to .env and set IPC_SECRET to a real random value
    echo        ^(e.g. `openssl rand -hex 32`^). Rust and Python both refuse to start without it.
    pause
    exit /b 1
)
for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%~dp0.env") do (
    if not "%%~A"=="" set "%%~A=%%~B"
)

REM Fail fast and loudly, here, rather than letting Rust exit(1) into a redirected log
REM nobody reads. Same condition main.py (SEC-01) and main.rs (SEC-05) enforce.
if not defined IPC_SECRET goto :no_secret
if "%IPC_SECRET%"=="default_secret" goto :no_secret
goto :secret_ok
:no_secret
echo [FAIL] IPC_SECRET is missing or still "default_secret" in .env.
echo        Rust governance and the Python orchestrator both refuse to start on this
echo        value ^(SEC-01 / SEC-05^) -- on purpose, so it fails loudly instead of
echo        running an unauthenticated loopback. Set it and re-run.
pause
exit /b 1
:secret_ok
echo [ ok ] .env loaded. IPC_SECRET set, VISION_SOURCE=%VISION_SOURCE%, AUDIO_OUTPUT_TARGET=%AUDIO_OUTPUT_TARGET%

REM ---------------------------------------------------------------------------
REM BOOT-02. Locate Julia instead of hardcoding one machine's juliaup path.
REM
REM This used to be a literal
REM     %USERPROFILE%\.julia\juliaup\julia-1.12.6+0.x64.w64.mingw32\bin\julia.exe
REM which is (a) a juliaup layout, (b) pinned to one patch release, and (c) not how Julia
REM is installed on this machine at all -- it lives in
REM %LOCALAPPDATA%\Programs\Julia-1.12.7\bin and is on PATH. The result in logs\julia.log
REM was the entire log, 44 bytes of it:
REM
REM     The system cannot find the path specified.
REM
REM cmd /k then held the window open showing nothing, so the physics tier looked started.
REM Every TTC and lethality dispatch fell through to "[Julia: timeout]", which main.py
REM cannot distinguish from Julia being slow.
REM
REM PATH first, juliaup layout second (any version, newest match wins by dir order),
REM then give up with an actionable message rather than an unexplained empty log.
set "JULIA_EXE="
for /f "delims=" %%J in ('where julia 2^>nul') do if not defined JULIA_EXE set "JULIA_EXE=%%J"
if not defined JULIA_EXE for /f "delims=" %%J in ('dir /b /s "%USERPROFILE%\.julia\juliaup\julia-*\bin\julia.exe" 2^>nul') do if not defined JULIA_EXE set "JULIA_EXE=%%J"
if not defined JULIA_EXE (
    echo [warn] julia.exe not found on PATH or under %%USERPROFILE%%\.julia\juliaup.
    echo        The physics tier will not start; TTC/lethality degrade to "[Julia: timeout]".
    echo        Install from https://julialang.org/downloads/ then:
    echo            julia -e "using Pkg; Pkg.add([\"ZMQ\", \"JSON\"])"
) else (
    echo [ ok ] julia          %JULIA_EXE%
)

REM ---------------------------------------------------------------------------
REM BOOT-04. Same treatment for cargo and adb, for the same reason: a bare command name
REM in a `start ... cmd /k` window fails into a redirected log, not onto your screen.
REM adb ships with the Android SDK platform-tools and is very often NOT on PATH --
REM tools\phone_preflight.py already carries this exact search list; kept in sync with it.
set "CARGO_EXE="
for /f "delims=" %%C in ('where cargo 2^>nul') do if not defined CARGO_EXE set "CARGO_EXE=%%C"
if not defined CARGO_EXE if exist "%USERPROFILE%\.cargo\bin\cargo.exe" set "CARGO_EXE=%USERPROFILE%\.cargo\bin\cargo.exe"
if not defined CARGO_EXE (
    echo [FAIL] cargo not found on PATH or in %%USERPROFILE%%\.cargo\bin.
    echo        Rust governance cannot start, and main.py's startup heartbeat connect to
    echo        :9000 depends on it. Install Rust from https://rustup.rs and re-run.
    pause
    exit /b 1
)
echo [ ok ] cargo          %CARGO_EXE%

set "ADB_EXE="
for /f "delims=" %%D in ('where adb 2^>nul') do if not defined ADB_EXE set "ADB_EXE=%%D"
if not defined ADB_EXE if exist "%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe" set "ADB_EXE=%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"
if not defined ADB_EXE if exist "%ANDROID_HOME%\platform-tools\adb.exe" set "ADB_EXE=%ANDROID_HOME%\platform-tools\adb.exe"
if not defined ADB_EXE if exist "%ANDROID_SDK_ROOT%\platform-tools\adb.exe" set "ADB_EXE=%ANDROID_SDK_ROOT%\platform-tools\adb.exe"
if not defined ADB_EXE (
    echo [warn] adb not found. Both phone forwards will be skipped: no camera frames and
    echo        no spoken guidance on the phone. Install Android platform-tools or set
    echo        ANDROID_HOME. `python tools\phone_preflight.py` diagnoses this in detail.
) else (
    echo [ ok ] adb            %ADB_EXE%
)

REM ---------------------------------------------------------------------------
REM BOOT-05. The dashboard's port is load-bearing and vite will silently give it up.
REM vite.config.ts pins 3000 but sets `strictPort: false`, so when 3000 is taken vite
REM prints "Port 3000 is in use, trying another one..." and serves :3001 instead. main.py's
REM CORS allowlist (BUG-17) contains 3000 and 5173 only, so the dashboard then loads,
REM renders, and has every single API call rejected by the browser's preflight before it
REM reaches FastAPI -- a blank-but-alive dashboard with no error anywhere on the laptop.
REM This is not hypothetical; logs\dashboard.log recorded exactly that fallback.
netstat -ano -p tcp | findstr /r /c:"LISTENING" | findstr /c:":3000 " >nul 2>&1
if not errorlevel 1 (
    echo [warn] Something is already LISTENING on :3000. vite will silently move the
    echo        dashboard to :3001, which is NOT in main.py's CORS allowlist -- the UI will
    echo        load but every API call will be blocked by the browser. Free :3000 first,
    echo        or add http://localhost:3001 to DASHBOARD_ORIGINS in .env.
)
echo.

echo [1/5] Booting Rust Safety Governance Daemon...  (-^> logs\rust.log)
start "Rust Watchdog" cmd /k "cd /d %~dp0rust_governance && ("%CARGO_EXE%" run > %~dp0logs\rust.log 2>&1)"
timeout /t 2 /nobreak >nul

echo [2/5] Booting Julia Physics Microservice...  (-^> logs\julia.log)
REM Expect logs\julia.log to stay EMPTY for the first 60-90 s: bridge.jl runs warm_jit()
REM (BUG-59) before it binds :5555, and that is the whole point of the warmup. LOG-01 made
REM the file populate at all -- Julia block-buffers a redirected stdout and this process
REM never exits, so every println now goes through a flushing log_line helper.
if defined JULIA_EXE (
    start "Julia Physics Engine" cmd /k "cd /d %~dp0julia_engine && ("%JULIA_EXE%" bridge.jl > %~dp0logs\julia.log 2>&1)"
    timeout /t 2 /nobreak >nul
) else (
    echo     Skipped -- see the julia warning above.
)

echo [2b] Face Recognition Sidecar (optional)...
if defined FACE_REC_ENABLED (
    start "Face Recognition" cmd /k "cd /d %~dp0face_recognition_service && (uv run uvicorn service:app --host 0.0.0.0 --port 8001 > %~dp0logs\face_recognition.log 2>&1)"
    timeout /t 3 /nobreak >nul
    echo     Face Recognition Sidecar started on :8001  (-^> logs\face_recognition.log)
) else (
    echo     Face Recognition disabled. Set FACE_REC_ENABLED=1 in .env to enable.
)

REM ============================================================================
REM [3a] BOTH phone forwards, BEFORE anything that needs them.
REM
REM BOOT-03. Only the audio forward (tcp:9101) was ever run here. The sensor forward was a
REM comment saying "Needs, one time: adb forward tcp:9100 tcp:9000" -- while CLAUDE.md,
REM SETUP_GUIDE_1.md and the .env comments all stated that "both mappings are now set up by
REM Boot-System.bat". They were not. On any machine where that command had not been typed
REM by hand in some previous session, phone_bridge_process.py started, connected to nothing,
REM and the orchestrator logged, every five seconds, forever:
REM
REM     Vision source 'phone_bridge' has produced no frame for 5 s (stalled=False).
REM
REM which is what logs\python.log is full of. Ordering also matters and was wrong: the
REM bridge was started at [4/5] and the audio forward set up afterwards at [4a].
REM
REM The two mappings are separate and point in OPPOSITE directions. The sensor forward
REM does nothing for audio and vice versa:
REM   tcp:9100 -> tcp:9000   phone  -> laptop   the eight sensor streams
REM   tcp:9101 -> tcp:9001   laptop -> phone    guidance audio (AUDIO-07)
REM
REM Laptop-local ends are deliberately in the 91xx range. `adb forward tcp:9000 tcp:9000`
REM -- which the bridge repo's own INTEGRATION.md tells you to run -- COLLIDES with
REM rust_governance, which binds loopback :9000 for the heartbeat. Whichever starts second
REM loses, and if adb wins, main.py's heartbeat talks to a phone that answers in a wire
REM format it cannot parse.
REM
REM Both are idempotent: --remove first, so re-running this script never stacks duplicates.
REM ============================================================================
echo [3a] Phone forwards (sensor + guidance audio)...
if not defined ADB_EXE (
    echo     [skip] adb unavailable; neither forward set up.
) else (
    "%ADB_EXE%" devices | findstr /r /c:"device$" >nul 2>&1
    if errorlevel 1 (
        echo     [warn] No device in `adb devices` state "device". Plug the phone in over USB,
        echo            accept the debugging prompt, and start capture in the companion app.
        echo            The forwards below will be created anyway and bind once it appears.
    )
    "%ADB_EXE%" forward --remove tcp:9100 >nul 2>&1
    "%ADB_EXE%" forward tcp:9100 tcp:9000 >nul 2>&1
    if errorlevel 1 (
        echo     [warn] adb forward tcp:9100 tcp:9000 FAILED. The phone bridge will receive no
        echo            camera frames or sensors, and main.py will log "produced no frame for 5 s"
        echo            on a loop. Check `adb devices`.
    ) else (
        echo     [ ok ] localhost:9100 -^> phone:9000   sensors/frames  ^(phone -^> laptop^)
    )
    "%ADB_EXE%" forward --remove tcp:9101 >nul 2>&1
    "%ADB_EXE%" forward tcp:9101 tcp:9001 >nul 2>&1
    if errorlevel 1 (
        echo     [warn] adb forward tcp:9101 tcp:9001 FAILED. The phone will get NO spoken
        echo            guidance. Guidance still plays on this laptop, so this degrades rather
        echo            than silences. Check `adb devices` and that the phone app is running.
    ) else (
        echo     [ ok ] localhost:9101 -^> phone:9001   guidance audio  ^(laptop -^> phone^)
        echo            The phone binds :9001 only while a capture session is RUNNING, so start
        echo            capture in the app if audio stays silent. Verify end to end with
        echo            `python tools\audio_loopback_check.py`.
    )
)

REM BOOT-07: refuse to start a SECOND orchestrator.
REM
REM Only one process can bind :8000. Starting a second one does not fail loudly - it boots all
REM the way through (loading the GPU detector, LLaVA, the whole stack, ~30 s of work), THEN dies
REM on `[Errno 10048] error while attempting to bind`, having also failed to bind :5554 and :5558
REM on the way past. What you are left with is a console full of plausible startup output ending
REM in a shutdown, and a system that still works because the FIRST instance is fine - so it reads
REM as "the engine crashed" when nothing crashed at all.
REM
REM Checking here turns 30 seconds of misleading output into one line. Observed exactly this on
REM 2026-09-01, which is why it exists.
netstat -ano | findstr /r /c:"TCP.*:8000 .*LISTENING" >nul 2>&1
if not errorlevel 1 (
    echo.
    echo   [STOP] Port 8000 is already in use - an orchestrator is already running.
    echo.
    echo          Only one can bind it. A second one would boot for ~30 seconds and then die
    echo          on WinError 10048, which looks like a crash but is not.
    echo.
    echo          Use the running one, or stop it first:
    echo            powershell -Command "Get-Process python ^| Stop-Process -Force"
    echo.
    pause
    exit /b 1
)

echo [3/5] Booting Python Intelligence Core...  (own console -- also captures the in-process C++ vision module's output)
REM -u because a redirected Python stdout block-buffers; the orchestrator's window is not
REM redirected, but keep the flag so piping this window's output anywhere still works.
start "Python Logic" cmd /k "cd /d %~dp0python_engine && uv run python -u run_server.py"
timeout /t 2 /nobreak >nul

echo [4/5] Phone vision input...
REM The standalone BlindAssistant.exe (its own DirectShow camera + SAPI voice) is not part of
REM this topology -- it has no mechanism to consume a phone's video stream, only a local
REM webcam. Phone frames reach the vision pipeline through blind_vision.pyd running *inside*
REM this Python process instead (VISION_SOURCE=phone_bridge in .env), fed by
REM phone_bridge_process.py below as a separate process publishing over ZMQ on :5560.
REM The adb forward it needs is now set up at [3a] above, before this starts.
start "Phone Bridge" cmd /k "cd /d %~dp0python_engine && (uv run python -u bridges\phone_bridge_process.py --port 9100 > %~dp0logs\phone_bridge.log 2>&1)"
echo     Phone bridge started (-^> logs\phone_bridge.log). It locates the companion repo's
echo     receiver.py automatically ^(sibling "blind app" checkout^); set PHONE_BRIDGE_REPO in
echo     .env only if yours lives elsewhere. See mobile_app\README.md.

echo [4b] Voice commands from the phone's microphone (optional)...
REM Feature-request addition. Subscribes to the SAME ZMQ endpoint as the phone bridge above
REM (:5560, topic "audio") -- no new adb forward needed for this one: mic audio already rides
REM the existing tcp:9100->9000 forward as part of the sensor stream. This is a *different* new
REM channel than AUDIO_OUTPUT_TARGET=phone (that one is laptop-to-phone speech, tcp:9101->9001,
REM see .env.example) -- this one is phone-to-laptop, for recognizing what the user says.
REM Written and tested against synthetic audio (tests/test_mic_listener.py) but never run
REM against a real phone mic -- watch logs\mic_listener.log the first time.
start "Phone Mic Listener" cmd /k "cd /d %~dp0python_engine && (uv run python -u mic_listener.py > %~dp0logs\mic_listener.log 2>&1)"
echo     Started (-^> logs\mic_listener.log). Needs the phone bridge above already running.
echo     Use `python mic_listener.py --local-mic` instead to test with this machine's own
echo     microphone when no phone is connected.

REM ---------------------------------------------------------------------------------------
REM Live detection viewer (UX-05). Optional, off by default.
REM
REM Draws the detector's bounding boxes, distances and hazard colours on this screen, so
REM "the detector found nothing" and "the detector found something and the logic above it
REM discarded it" stop looking identical. Independent of the orchestrator: it subscribes to
REM the same bridge PUB socket and runs its own detector, so it keeps working while the
REM orchestrator is restarting.
REM
REM NOT started by default because it runs a SECOND copy of YOLO on the same frames. On the
REM RTX 3050 the two coexist (~10 ms of GPU each), but if you are measuring the orchestrator's
REM frame budget you want this window closed. Set SHOW_DETECTION_VIEWER=1 to launch it.
if /I "%SHOW_DETECTION_VIEWER%"=="1" (
    start "Detection Viewer" cmd /k "cd /d %~dp0 && uv run python -u tools\detection_viewer.py"
    echo     Detection viewer started ^(SHOW_DETECTION_VIEWER=1^). Press q to close it.
) else (
    echo     Detection viewer NOT started. Set SHOW_DETECTION_VIEWER=1 to see bounding boxes,
    echo     or run: uv run python tools\detection_viewer.py
)

echo [5/5] Booting React UI Dashboard  (the monitoring station -- http://localhost:3000)...
REM Deliberately NOT redirected to a file: this is the one window whose first three lines you
REM need to read, because vite prints the port it actually got (see BOOT-05 above) and
REM SystemLogHub does not tail a dashboard log.
start "UI Dashboard" cmd /k "cd /d %~dp0ui_dashboard && npm run dev"


echo.
echo All subsystems online. Open http://localhost:3000 for live telemetry AND aggregated logs
echo from every process above (Python's own window shows Python + the in-process C++ module
echo directly; Rust/Julia/phone-bridge logs reach the dashboard via the redirected files).
echo.
echo If something looks wrong, check in this order:
echo   logs\rust.log          should show "TCP Heartbeat listener bound successfully"
echo   logs\julia.log         empty for 60-90 s is NORMAL (JIT warmup), then "[Julia ZMQ] JIT warm in ..."
echo   logs\phone_bridge.log  needs a phone with capture RUNNING, not just the app open
echo   python tools\phone_preflight.py      re-checks both forwards and the device
echo   python tools\audio_loopback_check.py real tone through the real wire format; LISTEN
echo   python tools\detection_viewer.py     SEE the boxes -- fastest way to tell whether the
echo                                        detector or the logic above it is at fault
echo.
echo In the Python window, the first lines tell you what you actually got:
echo   "[BOOT] ... event loop: _WindowsSelectorEventLoop"  else zmq WILL fail at runtime (BOOT-06)
echo   "[GPU_VISION] YOLO11s on CUDAExecutionProvider"     else it silently fell back to CPU
echo   "Real intrinsics adopted: fx=..."                   else distances use a guessed focal (DEPTH-01)
echo.
echo Latency warnings now name their frame and backend:
echo   [frame #812 age=97ms backend=gpu-cuda] Laptop pipeline latency ...
echo A large age with a small total means the pipeline is BEHIND, not slow -- a different fix.
pause
endlocal
