from setuptools import setup, Extension
import pybind11
import os

# Define paths
opencv_include = os.environ.get("OPENCV_INCLUDE_DIR", r"d:\DRDO\opencv\build\include")
opencv_lib_dir = os.environ.get("OPENCV_LIB_DIR", r"d:\DRDO\opencv\build\x64\vc16\lib")
source_dir = os.environ.get("BLIND_ASSISTANT_SOURCE_DIR", r"d:\DRDO\BlindAssistant")

ext_modules = [
    Extension(
        "blind_vision",
        sources=[
            rf"{source_dir}\blind_vision.cpp",
            rf"{source_dir}\HybridVisionEngine.cpp",
            rf"{source_dir}\KalmanTracker.cpp",
            rf"{source_dir}\KinematicsEngine.cpp",
            # rf"{source_dir}\OccupancyGrid.cpp",
        ],
        include_dirs=[
            pybind11.get_include(),
            opencv_include,
            source_dir
        ],
        library_dirs=[opencv_lib_dir],
        libraries=["opencv_world4120"], 
        language="c++",
        extra_compile_args=["/std:c++17", "/O2"]
    )
]

setup(
    name="blind_vision",
    ext_modules=ext_modules,
)
