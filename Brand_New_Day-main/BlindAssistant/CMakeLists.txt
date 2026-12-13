cmake_minimum_required(VERSION 3.10)
project(BlindAssistant CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# Find OpenCV
find_package(OpenCV REQUIRED)

# Include directories
include_directories(${OpenCV_INCLUDE_DIRS} ${CMAKE_CURRENT_SOURCE_DIR})

# Source files for the core engine
set(CORE_SOURCES
    HybridVisionEngine.cpp
    KalmanTracker.cpp
    KinematicsEngine.cpp
    OccupancyGrid.cpp
    VerifyPipeline.cpp
    VoiceGuidance.cpp
)

# OS-specific linking and executables
if(WIN32)
    # Windows GUI Executable
    add_executable(BlindAssistant BlindAssistant_VC.cpp ${CORE_SOURCES})
    target_link_libraries(BlindAssistant ${OpenCV_LIBS})
    # Windows requires winmm for audio, and COM for SAPI
    target_link_libraries(BlindAssistant winmm ole32 oleaut32)
else()
    # Linux Headless Executable (Raspberry Pi/Jetson)
    add_executable(BlindAssistant_Headless BlindAssistant_Headless.cpp ${CORE_SOURCES})
    target_link_libraries(BlindAssistant_Headless ${OpenCV_LIBS} pthread)
    # On Linux/macOS, we'll use espeak/ALSA via system calls, no extra static libs needed.
endif()

# Python bindings (optional, builds blind_vision.pyd / blind_vision.so if pybind11 is available)
find_package(pybind11 CONFIG)
if(pybind11_FOUND)
    pybind11_add_module(blind_vision blind_vision.cpp ${CORE_SOURCES})
    target_link_libraries(blind_vision PRIVATE ${OpenCV_LIBS})
    if(WIN32)
        target_link_libraries(blind_vision PRIVATE winmm ole32 oleaut32)
    endif()
endif()
