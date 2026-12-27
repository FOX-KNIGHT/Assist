import os
import subprocess
import sys
from setuptools import Extension, setup
import pybind11

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
DEFAULT_SRC_DIR = os.path.join(REPO, "native", "vision_core")
source_dir = os.environ.get("BLIND_ASSISTANT_SOURCE_DIR", DEFAULT_SRC_DIR)


def _pkg_config_flags():
    env = os.environ.copy()
    extra_pc_dirs = [
        "/opt/homebrew/opt/opencv/lib/pkgconfig",
        "/usr/local/opt/opencv/lib/pkgconfig",
    ]
    existing_pc = env.get("PKG_CONFIG_PATH", "")
    pc_parts = [p for p in extra_pc_dirs if os.path.isdir(p)]
    if existing_pc:
        pc_parts.append(existing_pc)
    if pc_parts:
        env["PKG_CONFIG_PATH"] = os.pathsep.join(pc_parts)

    for pkg in ("opencv4", "opencv5", "opencv"):
        try:
            cflags = subprocess.check_output(["pkg-config", "--cflags", pkg], env=env, text=True).split()
            libs = subprocess.check_output(["pkg-config", "--libs", pkg], env=env, text=True).split()
            inc = [f[2:] for f in cflags if f.startswith("-I")]
            lib_dirs = [f[2:] for f in libs if f.startswith("-L")]
            lib_names = [f[2:] for f in libs if f.startswith("-l")]
            if inc or lib_names:
                return inc, lib_dirs, lib_names, pkg
        except Exception:
            continue
    return [], [], [], ""


include_dirs = [pybind11.get_include(), source_dir]
library_dirs = []
libraries = []
extra_compile_args = []
extra_link_args = []

if sys.platform == "win32":
    import glob
    default_ocv = os.path.join(REPO, "native", "opencv", "build")
    opencv_include = os.environ.get("OPENCV_INCLUDE_DIR", os.path.join(default_ocv, "include"))
    opencv_lib_dir = os.environ.get("OPENCV_LIB_DIR", os.path.join(default_ocv, "x64", "vc16", "lib"))
    world_lib = os.environ.get("OPENCV_WORLD_LIB")
    if not world_lib and os.path.isdir(opencv_lib_dir):
        matches = sorted(
            os.path.splitext(os.path.basename(p))[0]
            for p in glob.glob(os.path.join(opencv_lib_dir, "opencv_world*.lib"))
            if not os.path.basename(p).lower().endswith("d.lib")
        )
        if matches:
            world_lib = matches[-1]
    include_dirs.append(opencv_include)
    library_dirs.append(opencv_lib_dir)
    libraries.extend([world_lib or "opencv_world4120", "winmm", "ole32", "oleaut32"])
    extra_compile_args.extend(["/std:c++17", "/O2", "/EHsc"])
else:
    inc, ldirs, lnames, matched_pkg = _pkg_config_flags()
    if not inc:
        for cand in (
            "/opt/homebrew/opt/opencv/include/opencv5",
            "/opt/homebrew/opt/opencv/include/opencv4",
            "/usr/local/include/opencv5",
            "/usr/local/include/opencv4",
            "/usr/include/opencv4",
        ):
            if os.path.isdir(cand):
                inc = [cand]
                break
    if not ldirs and os.path.isdir("/opt/homebrew/opt/opencv/lib"):
        ldirs = ["/opt/homebrew/opt/opencv/lib"]
    fallback_libs = ["opencv_core", "opencv_imgproc", "opencv_imgcodecs", "opencv_video", "opencv_dnn", "opencv_objdetect"]
    if matched_pkg == "opencv5" or any("opencv5" in d for d in inc):
        fallback_libs.append("opencv_xobjdetect")
    include_dirs.extend(inc)
    library_dirs.extend(ldirs)
    libraries.extend(lnames or fallback_libs)
    extra_compile_args.extend(["-std=c++17", "-O3", "-fPIC"])
    if sys.platform == "darwin":
        extra_compile_args.append("-mmacosx-version-min=12.0")

ext_modules = [
    Extension(
        "blind_vision",
        sources=[
            os.path.join(source_dir, "blind_vision.cpp"),
            os.path.join(source_dir, "HybridVisionEngine.cpp"),
            os.path.join(source_dir, "KalmanTracker.cpp"),
            os.path.join(source_dir, "KinematicsEngine.cpp"),
            os.path.join(source_dir, "OccupancyGrid.cpp"),
        ],
        include_dirs=include_dirs,
        library_dirs=library_dirs,
        libraries=libraries,
        language="c++",
        extra_compile_args=extra_compile_args,
        extra_link_args=extra_link_args,
    )
]

setup(
    name="blind_vision",
    ext_modules=ext_modules,
)
