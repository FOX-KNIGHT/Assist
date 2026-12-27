cmake_minimum_required(VERSION 3.16)
project(BlindAssistant CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

# Find OpenCV (respects OpenCV_DIR / CMAKE_PREFIX_PATH on Windows, macOS Homebrew, and Linux)
find_package(OpenCV REQUIRED)

include_directories(${OpenCV_INCLUDE_DIRS} ${CMAKE_CURRENT_SOURCE_DIR})

set(CORE_SOURCES
    HybridVisionEngine.cpp
    KalmanTracker.cpp
    KinematicsEngine.cpp
    OccupancyGrid.cpp
    VerifyPipeline.cpp
)

if(WIN32)
    # Windows GUI Executable (WIN32 subsystem matches wWinMain entrypoint)
    add_executable(BlindAssistant WIN32 BlindAssistant_VC.cpp VoiceGuidance.cpp ${CORE_SOURCES})
    target_link_libraries(BlindAssistant PRIVATE ${OpenCV_LIBS} winmm ole32 oleaut32 ws2_32 comctl32)
    # Headless CLI verification target on Windows
    add_executable(BlindAssistant_Verify VerifyMain.cpp VerifyPipeline.cpp KalmanTracker.cpp KinematicsEngine.cpp OccupancyGrid.cpp)
    target_link_libraries(BlindAssistant_Verify PRIVATE ${OpenCV_LIBS})
else()
    # macOS ARM64 / Linux Headless Executable (supports --verify flag and camera loop)
    add_executable(BlindAssistant_Headless BlindAssistant_Headless.cpp VoiceGuidance.cpp ${CORE_SOURCES})
    target_link_libraries(BlindAssistant_Headless PRIVATE ${OpenCV_LIBS} pthread)
endif()

option(REQUIRE_PYBIND11 "Fail CMake configure if pybind11 is not found" OFF)

# Python bindings (builds blind_vision.pyd / blind_vision.so if pybind11 is available)
set(PYBIND11_FINDPYTHON ON)
find_package(Python3 COMPONENTS Interpreter Development QUIET)
find_package(pybind11 CONFIG QUIET)
if(NOT pybind11_FOUND AND Python3_FOUND)
    execute_process(
        COMMAND "${Python3_EXECUTABLE}" -m pybind11 --cmakedir
        OUTPUT_VARIABLE _pybind11_dir
        OUTPUT_STRIP_TRAILING_WHITESPACE
        ERROR_QUIET
    )
    if(_pybind11_dir)
        find_package(pybind11 CONFIG QUIET PATHS "${_pybind11_dir}")
    endif()
endif()

if(pybind11_FOUND)
    pybind11_add_module(blind_vision blind_vision.cpp ${CORE_SOURCES})
    target_link_libraries(blind_vision PRIVATE ${OpenCV_LIBS})
    if(WIN32)
        target_link_libraries(blind_vision PRIVATE winmm ole32 oleaut32)
    endif()
elseif(REQUIRE_PYBIND11)
    message(FATAL_ERROR "pybind11 not found (REQUIRE_PYBIND11=ON). Install pybind11 into the target Python env.")
else()
    message(WARNING "pybind11 not found; skipping blind_vision Python extension build.")
endif()
