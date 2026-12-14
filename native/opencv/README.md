# `opencv/` — the OpenCV Windows SDK (third-party)

**Not our code.** OpenCV **4.12.0**, the prebuilt Windows SDK, extracted here so the C++ vision core
and its pybind11 module can build and load.

This directory is `.gitignore`d, which is why it is absent from a fresh clone.

---

## What is here

**In this checkout the SDK is complete**, contrary to the older `ASSET-03` note in `../CLAUDE.md`
which described it as licence files only. Verified:

```
opencv/build/x64/vc16/lib/opencv_world4120.lib      link target
opencv/build/x64/vc16/lib/opencv_world4120d.lib     debug
opencv/build/x64/vc16/bin/opencv_world4120.dll      runtime — the one that matters
opencv/build/x64/vc16/bin/opencv_world4120d.dll     debug runtime
opencv/build/x64/vc16/bin/opencv_videoio_ffmpeg4120_64.dll
opencv/build/include/opencv2/                       headers
opencv/build/etc/haarcascades/  lbpcascades/        cascade XML
opencv/build/OpenCVConfig.cmake                     for the CMake path
```

---

## Why it has to be here

Three separate failure modes all used to surface as the single line
`Vision engine offline! C++ core unavailable`:

1. **Never built.**
2. **Build failed** — `../python_engine/setup.py` hardcodes `d:\DRDO\...` unless
   `OPENCV_INCLUDE_DIR` / `OPENCV_LIB_DIR` / `BLIND_ASSISTANT_SOURCE_DIR` are set. `build_ext.bat`
   now derives all three from its own location and checks them **before** invoking MSVC (BUILD-01).
3. **Built, but the DLLs are unreachable** — Python 3.8+ **ignores `PATH`** for an extension's DLL
   dependencies, so `opencv_world4120.dll` cannot be found however you set `PATH`. This is handled
   with `os.add_dll_directory` at the **top of `main.py`, at module scope** (BUG-62).

The environment variable is **`OPENCV_DLL_DIR`**, not `OPENCV_BIN_DIR`, and it falls back to this
directory's own `build/x64/vc16/bin`.

`_has_opencv_dll()` requires the directory to **actually contain** an `opencv_world*.dll` rather than
merely exist — because a real `.env` here once pointed it at `C:\Windows\System32`, which passes an
`isdir` check and then suppresses the working fallback.

---

## Building against it

`build_ext.bat` handles this automatically. To override:

```bat
set OPENCV_INCLUDE_DIR=<repo>\opencv\build\include
set OPENCV_LIB_DIR=<repo>\opencv\build\x64\vc16\lib
set OPENCV_DLL_DIR=<repo>\opencv\build\x64\vc16\bin
build_ext.bat
```

And in `.env`, for the orchestrator to load the built `.pyd`:

```env
OPENCV_DLL_DIR=<repo>\opencv\build\x64\vc16\bin
```

---

## Version compatibility

The Python side pins `opencv-python==4.10.0.84`; this SDK is 4.12.0. The pip wheel and this SDK are
**separate installations** and do not need to match — the wheel serves `import cv2`, this SDK serves
the C++ link. What *must* match is the SDK the `.pyd` was linked against and the DLL it finds at
load time.

Note the API difference the codebase already works around: **OpenCV 4 returns `HoughLinesP` as
`(N,1,4)`, OpenCV 5 as `(N,4)`**. The common `lines[:, 0]` idiom yields scalar ints on 5.x — it
raises on unpack, or silently iterates garbage. Use `perception._hough_segments()`.
(`../face_recognition_service/` runs `opencv-python>=5.0` in its own venv, which is one of the
reasons it *has* its own venv.)

---

## Licence

Apache 2.0. `opencv/build/etc/licenses/` carries the third-party notices for the bundled codecs and
libraries.

---

## Getting it

https://github.com/opencv/opencv/releases/download/4.12.0/opencv-4.12.0-windows.exe

Self-extracting; extract so that `opencv/build/x64/vc16/lib/opencv_world4120.lib` exists at that
path relative to the repo root.

`Setup-Dependencies.bat` is supposed to do this. **That script has never been run end to end.**
