@echo off
setlocal
echo Building BlindAssistant C++ Vision Core (blind_vision.pyd)

REM ============================================================================
REM BUILD-01. This script used to run `python setup.py build_ext --inplace` with none of
REM the three environment variables setup.py actually reads, so setup.py fell back to its
REM hardcoded defaults -- `d:\DRDO\opencv\build\include`, `d:\DRDO\opencv\build\x64\vc16\lib`
REM and `d:\DRDO\BlindAssistant` -- which are one long-gone developer's machine. The build
REM failed on a missing include path, and because `blind_vision` is imported under a
REM try/except in main.py, the only downstream symptom was:
REM
REM     Vision engine offline! C++ core unavailable
REM
REM the identical message you get for a .pyd that loads but can't find its DLLs (BUG-62)
REM and for one that was never built at all. Three distinct failures, one message.
REM
REM Every path below now derives from %~dp0 (this script's own location), matching the
REM convention the rest of the repo follows -- os.path.abspath(__file__) in Python,
REM GetModelsDir() in C++ -- rather than the caller's working directory. Set any of the
REM three variables yourself to override.
REM ============================================================================

set "REPO_ROOT=%~dp0.."
if not defined BLIND_ASSISTANT_SOURCE_DIR set "BLIND_ASSISTANT_SOURCE_DIR=%REPO_ROOT%\native\vision_core"
if not defined OPENCV_INCLUDE_DIR set "OPENCV_INCLUDE_DIR=%REPO_ROOT%\native\opencv\build\include"
if not defined OPENCV_LIB_DIR set "OPENCV_LIB_DIR=%REPO_ROOT%\native\opencv\build\x64\vc16\lib"

echo   source : %BLIND_ASSISTANT_SOURCE_DIR%
echo   include: %OPENCV_INCLUDE_DIR%
echo   lib    : %OPENCV_LIB_DIR%
echo.

REM Check the inputs BEFORE invoking MSVC, so a missing SDK reads as a missing SDK rather
REM than as several hundred lines of C1083.
if not exist "%BLIND_ASSISTANT_SOURCE_DIR%\blind_vision.cpp" (
    echo [FAIL] blind_vision.cpp not found under %BLIND_ASSISTANT_SOURCE_DIR%
    echo        Set BLIND_ASSISTANT_SOURCE_DIR to the directory holding the C++ core.
    exit /b 1
)
if not exist "%OPENCV_INCLUDE_DIR%\opencv2\opencv.hpp" (
    echo [FAIL] OpenCV headers not found: %OPENCV_INCLUDE_DIR%\opencv2\opencv.hpp
    echo.
    echo        The repo's own opencv\ directory currently contains only license files --
    echo        the SDK itself is not committed. Download the OpenCV Windows release and
    echo        extract it so that opencv\build\ sits at the repo root, or point
    echo        OPENCV_INCLUDE_DIR / OPENCV_LIB_DIR at an existing install:
    echo.
    echo            set OPENCV_INCLUDE_DIR=C:\path\to\opencv\build\include
    echo            set OPENCV_LIB_DIR=C:\path\to\opencv\build\x64\vc16\lib
    echo            build_ext.bat
    echo.
    echo        setup.py links against opencv_world4120, so a 4.12.0 build is expected.
    exit /b 1
)
if not exist "%OPENCV_LIB_DIR%" (
    echo [FAIL] OpenCV lib directory not found: %OPENCV_LIB_DIR%
    exit /b 1
)

REM Build with the SAME interpreter the orchestrator runs on. A bare `python` here picks up
REM whatever is first on PATH -- on this machine that is the Windows Store app-execution
REM alias, which prints "Python was not found; run without arguments to install from the
REM Microsoft Store" and exits 9009. A .pyd is ABI-locked to the interpreter that built it,
REM so building with a different Python than python_engine\.venv also produces an extension
REM that imports nowhere.
set "PY_CMD=uv run python"
where uv >nul 2>&1
if errorlevel 1 (
    if exist "%REPO_ROOT%\services\orchestrator\.venv\Scripts\python.exe" (
        set "PY_CMD=%REPO_ROOT%\services\orchestrator\.venv\Scripts\python.exe"
    ) else (
        set "PY_CMD=python"
    )
)

pushd "%REPO_ROOT%\services\orchestrator"

REM BUILD-02. This checked for pybind11 but not setuptools, and `uv`-created venvs do NOT
REM ship setuptools (pip-created ones do, which is why this went unnoticed). The build then
REM died on `ModuleNotFoundError: No module named 'setuptools'` from setup.py's own first
REM line -- after printing "Compiling with setuptools...", so the message immediately above
REM the traceback named the very thing that was missing.
%PY_CMD% -c "import setuptools" >nul 2>&1
if errorlevel 1 (
    echo setuptools not found! Installing...
    %PY_CMD% -m pip install setuptools wheel
    if errorlevel 1 (
        echo [FAIL] Could not install setuptools.
        popd
        exit /b 1
    )
)

%PY_CMD% -c "import pybind11" >nul 2>&1
if errorlevel 1 (
    echo pybind11 not found! Installing...
    %PY_CMD% -m pip install pybind11
    if errorlevel 1 (
        echo [FAIL] Could not install pybind11.
        popd
        exit /b 1
    )
)

echo Compiling with setuptools...
%PY_CMD% setup.py build_ext --inplace
if errorlevel 1 (
    echo [FAIL] Build failed.
    popd
    exit /b 1
)

popd
echo.
echo Build succeeded! The .pyd is now in services\orchestrator\.
echo.
REM BUG-62. Building it is not enough on Windows. Python 3.8+ ignores PATH when resolving an
REM extension's DLL dependencies, so opencv_world4120.dll is unreachable however you set
REM PATH -- it needs os.add_dll_directory, which main.py does at import time. main.py tries
REM OPENCV_DLL_DIR first and then falls back to the repo's own native\opencv\build\x64\vc16\bin,
REM and it validates that the directory actually CONTAINS an opencv_world*.dll rather than
REM merely existing (a real .env in this project once pointed it at C:\Windows\System32,
REM which passes an isdir check and then suppresses the working fallback).
if exist "%REPO_ROOT%\native\opencv\build\x64\vc16\bin\opencv_world*.dll" (
    echo   DLLs: found native\opencv\build\x64\vc16\bin -- main.py will pick this up automatically.
) else (
    echo   NOTE: no opencv_world*.dll under native\opencv\build\x64\vc16\bin. Set OPENCV_DLL_DIR in
    echo         .env to the directory that has it, or the extension will build fine and
    echo         still report "Vision engine offline" at runtime.
)
exit /b 0
