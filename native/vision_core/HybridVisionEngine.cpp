// HybridVisionEngine.cpp - Real-World Industry Product Vision Engine
// BlindAssistant VC++ - Assistive Vision & Navigation Platform
// Pure hardware & live camera processing (No mock or synthetic injections)

#include "HybridVisionEngine.h"
#include "SafetyConstants.h"
#include <algorithm>
#include <cmath>
#include <cstdlib>
#if defined(__has_include)
#if __has_include(<opencv2/core/cuda.hpp>)
#include <opencv2/core/cuda.hpp>
#define BLIND_HAS_CUDA_HEADER 1
#endif
#endif
#ifdef _WIN32
#define NOMINMAX
#include <windows.h>
#else
#include <unistd.h>
#endif
#include <vector>
#include <iostream>

// BUG-31 fix: the YOLO decode loop computed `classIdPoint` via minMaxLoc and then discarded it,
// hardcoding every single detection to the string "YOLO Threat". The consequences reached across
// the whole system:
//   * Python's `label in vehicle_labels` ({"bus","car","truck",...}) never matched, so the Julia
//     physics tier was only ever reachable via the hazard_level >= 3 branch.
//   * `"chair" in label` never matched, so the chair/seating finder was unreachable.
//   * KinematicsEngine::EstimateMonocularHeuristicKinematics fell through every label test to the
//     1.5 m "person" default, so a bus and a pothole were assigned identical assumed heights —
//     making every monocular depth estimate for vehicles badly wrong.
//   * EstimateDynamicMass returned 0.0 for everything, discarding real semantic mass.
// YOLO11 is trained on COCO; the class list is restored here so the label the network actually
// predicted survives into the rest of the pipeline.
static const char* const COCO_CLASSES[] = {
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog",
    "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella",
    "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball", "kite",
    "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket", "bottle",
    "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange",
    "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant",
    "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard", "cell phone",
    "microwave", "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase", "scissors",
    "teddy bear", "hair drier", "toothbrush"
};
static const int COCO_CLASS_COUNT = (int)(sizeof(COCO_CLASSES) / sizeof(COCO_CLASSES[0]));

static std::string CocoLabel(int classId) {
    if (classId >= 0 && classId < COCO_CLASS_COUNT) {
        return std::string(COCO_CLASSES[classId]);
    }
    return "Unknown Object";
}

std::string GetModelsDir() {
#ifdef _WIN32
    char buffer[MAX_PATH];
    HMODULE hModule = NULL;
    GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                       (LPCSTR)&GetModelsDir, &hModule);
    GetModuleFileNameA(hModule, buffer, MAX_PATH);
    std::string path(buffer);
    std::string::size_type pos = path.find_last_of("\\/");
    std::string moduleDir = (pos != std::string::npos) ? path.substr(0, pos) : "";
    
    std::vector<std::string> candidates = {
        moduleDir + "\\models",
        moduleDir + "\\..\\models",
        moduleDir + "\\..\\..\\models",
        moduleDir + "\\..\\..\\..\\models",
        moduleDir + "\\..\\..\\..\\..\\models"
    };
    for (const auto& c : candidates) {
        DWORD attrs = GetFileAttributesA(c.c_str());
        if (attrs != INVALID_FILE_ATTRIBUTES && (attrs & FILE_ATTRIBUTE_DIRECTORY)) {
            return c;
        }
    }
#else
    // POSIX / macOS / Linux Fallback
    std::vector<std::string> candidates = {
        "models",
        "../models",
        "../../models",
        "../../../models"
    };
    for (const auto& c : candidates) {
        if (access(c.c_str(), F_OK) == 0) {
            return c;
        }
    }
#endif
    return "models"; // Fallback to cwd
}

HybridVisionEngine::HybridVisionEngine()
    : m_classifierLoaded(false) {
    
    // Feature 6: Dynamic Camera Calibration (AR-01 / SC-06)
    m_focalLength = Safety::DEFAULT_FOCAL_LENGTH_PX; // Default standard pinhole
    std::string modelsDir = GetModelsDir();
    // BUG-46 fix: these three paths were built with a hardcoded backslash regardless of platform.
    // On Windows that is merely redundant (OpenCV's file APIs accept forward slashes too, which is
    // why this went unnoticed), but on Linux/ARM a backslash is not a path separator at all — it is
    // a literal character in the filename. GetModelsDir()'s Linux branch correctly resolves the
    // "models" directory, but "models" + "\camera_intrinsics.yml" looks for a file literally named
    // "camera_intrinsics.yml" containing a backslash, which never exists. Reproduced live on this
    // pass: a Linux build reported all three assets missing even with a populated models/ directory,
    // silently forcing the generic-focal-length, no-Haar, HOG/Haar-only degraded path on every
    // Linux/ARM boot — compounding TRD debt #4. Forward slash resolves correctly on both platforms.
    std::string intrinsicsPath = modelsDir + "/camera_intrinsics.yml";
    
    try {
        cv::FileStorage fs(intrinsicsPath, cv::FileStorage::READ);
        if (fs.isOpened()) {
            cv::Mat cameraMatrix;
            fs["camera_matrix"] >> cameraMatrix;
            if (!cameraMatrix.empty()) {
                m_focalLength = (float)(cameraMatrix.at<double>(0,0) + cameraMatrix.at<double>(1,1)) / 2.0f;
                std::cout << "[VISION INIT] Loaded camera_intrinsics.yml. Focal length: " << m_focalLength << std::endl;
            }
        } else {
            // Safer generic fallback for a typical 65-degree FOV webcam at 640px width
            m_focalLength = (640.0f / 2.0f) / std::tan(65.0f * CV_PI / 360.0f);
            std::cout << "[VISION INIT] Warning: camera_intrinsics.yml missing. Using generic fallback " << m_focalLength << " focal length. Run calibrate_camera.py to fix." << std::endl;
        }
    } catch (const std::exception& e) {
        std::cerr << "[VISION INIT ERROR] Exception loading intrinsics: " << e.what() << std::endl;
    }

    // High industry contrast threshold (128.0) rejects ambient room shadows, wall breathing, and sensor noise
    m_mog2 = cv::createBackgroundSubtractorMOG2(500, Safety::MOG2_THRESHOLD, true);

    // Initialize OpenCV HOG Full-Body Pedestrian Detector for medium & long-range detection
    m_hogPeopleDetector.setSVMDetector(cv::HOGDescriptor::getDefaultPeopleDetector());

    std::string haarPath = modelsDir + "/haarcascade_frontalface_default.xml";
    if (m_personClassifier.load(haarPath)) {
        m_classifierLoaded = true;
        std::cout << "[VISION INIT] Successfully loaded Haar Cascade from: " << haarPath << std::endl;
    } else {
        std::cerr << "[VISION INIT ERROR] Failed to load Haar Cascade. Face detection will be degraded." << std::endl;
    }
    
    try {
        std::string yoloPath = modelsDir + "/yolo11s.onnx";
        m_yoloNet = cv::dnn::readNetFromONNX(yoloPath);
        // Feature 13: Edge TPU Coprocessor / NPU Offloading
        // OS-Aware Backend Selection:
        try {
#if defined(__aarch64__) || defined(__linux__)
            // For Raspberry Pi 5 (Linux ARM64), we enforce CPU backend since OpenVINO NPU is Intel-specific
            m_yoloNet.setPreferableBackend(cv::dnn::DNN_BACKEND_OPENCV);
            m_yoloNet.setPreferableTarget(cv::dnn::DNN_TARGET_CPU);
#else
            // On Windows laptops, attempt OpenVINO NPU
            m_yoloNet.setPreferableBackend(cv::dnn::DNN_BACKEND_DEFAULT);
            m_yoloNet.setPreferableTarget(cv::dnn::DNN_TARGET_NPU);
#endif
        } catch (...) {
            m_yoloNet.setPreferableBackend(cv::dnn::DNN_BACKEND_OPENCV);
            m_yoloNet.setPreferableTarget(cv::dnn::DNN_TARGET_CPU);
        }
        m_yoloLoaded = !m_yoloNet.empty();
        m_yoloAccelerated = false;
        if (m_yoloLoaded) {
            auto probe_forward = [&]() {
                cv::Mat probe = cv::Mat::zeros(Safety::MODEL_INPUT_SIZE, Safety::MODEL_INPUT_SIZE, CV_8UC3);
                cv::Mat blob = cv::dnn::blobFromImage(probe, 1 / 255.0,
                                                      cv::Size(Safety::MODEL_INPUT_SIZE, Safety::MODEL_INPUT_SIZE),
                                                      cv::Scalar(0, 0, 0), true, false);
                m_yoloNet.setInput(blob);
                m_yoloNet.forward();
            };

            bool cuda_ready = false;
            int cudaCount = 0;
#ifdef BLIND_HAS_CUDA_HEADER
            try {
                cudaCount = cv::cuda::getCudaEnabledDeviceCount();
            } catch (...) {
                cudaCount = 0;
            }
#endif
            if (cudaCount > 0) {
                try {
                    m_yoloNet.setPreferableBackend(cv::dnn::DNN_BACKEND_CUDA);
                    m_yoloNet.setPreferableTarget(cv::dnn::DNN_TARGET_CUDA);
                    probe_forward();
                    cuda_ready = true;
                    m_yoloAccelerated = true;
                    std::cout << "[VISION INIT] Successfully loaded YOLO11s ONNX model (CUDA GPU)."
                              << std::endl;
                } catch (const cv::Exception& e_cuda) {
                    std::cerr << "[VISION INIT] CUDA device present but backend rejected ("
                              << e_cuda.what() << "); trying the platform-default target next."
                              << std::endl;
                }
            } else {
                std::cerr << "[VISION INIT] No CUDA-capable device found (or OpenCV was built "
                          << "without CUDA support); trying the platform-default target."
                          << std::endl;
            }
            if (!cuda_ready) {
#if defined(__aarch64__) || defined(__linux__) || defined(__APPLE__)
                m_yoloNet.setPreferableBackend(cv::dnn::DNN_BACKEND_OPENCV);
                m_yoloNet.setPreferableTarget(cv::dnn::DNN_TARGET_CPU);
#else
                m_yoloNet.setPreferableBackend(cv::dnn::DNN_BACKEND_DEFAULT);
                m_yoloNet.setPreferableTarget(cv::dnn::DNN_TARGET_NPU);
#endif
            }

            if (cuda_ready) {
                // Already probed and confirmed above; nothing further to validate.
            } else try {
                probe_forward();
#if defined(__aarch64__) || defined(__linux__) || defined(__APPLE__)
                m_yoloAccelerated = false;
                std::cout << "[VISION INIT] Successfully loaded YOLO11s ONNX model (CPU)." << std::endl;
#else
                m_yoloAccelerated = true;
                std::cout << "[VISION INIT] Successfully loaded YOLO11s ONNX model (NPU)." << std::endl;
#endif
            } catch (const cv::Exception& e) {
                std::cerr << "[VISION INIT] Preferred DNN target was rejected at forward time ("
                          << e.what() << ")." << std::endl;
                std::cerr << "[VISION INIT] Retrying on DNN_BACKEND_OPENCV / DNN_TARGET_CPU."
                          << std::endl;
                m_yoloNet.setPreferableBackend(cv::dnn::DNN_BACKEND_OPENCV);
                m_yoloNet.setPreferableTarget(cv::dnn::DNN_TARGET_CPU);
                try {
                    probe_forward();
                    m_yoloAccelerated = false;
                    std::cout << "[VISION INIT] Successfully loaded YOLO11s ONNX model (CPU)."
                              << std::endl;
                } catch (const cv::Exception& e2) {
                    // Say it plainly. A silent drop to HOG/Haar is the failure mode this whole
                    // block exists to prevent.
                    std::cerr << "[VISION INIT ERROR] YOLO is UNUSABLE on this machine ("
                              << e2.what() << "). Detection will run HOG/Haar only, which is a "
                              << "large capability loss." << std::endl;
                    m_yoloLoaded = false;
                    m_yoloAccelerated = false;
                }
            }
        } else {
            std::cerr << "[VISION INIT ERROR] YOLO11s model is empty." << std::endl;
        }
    } catch (const std::exception& e) {
        std::cerr << "[VISION INIT ERROR] Failed to load YOLO11s model: " << e.what() << std::endl;
        m_yoloLoaded = false;
    } catch (...) {
        std::cerr << "[VISION INIT ERROR] Unknown exception loading YOLO11s model." << std::endl;
        m_yoloLoaded = false;
    }
    m_nextTrackId = 0;
}

// Shared by both the per-frame motion-crop loop and the periodic full-frame safety-net scan in
// DetectFrame below — decodes one YOLO forward pass over `roi` of `frame` into NMS-filtered
// detections appended to outDetections. See HybridVisionEngine.h for why this exists as its own
// method rather than being duplicated at both call sites.
void HybridVisionEngine::RunYoloOnRegion(cv::Mat& frame, const cv::Rect& roi, std::vector<HybridDetection>& outDetections) {
    cv::Mat rawCrop = frame(roi);
    if (rawCrop.empty()) return;

    // Aspect-preserving 416x416 letterbox (matching gpu_detector._letterbox)
    constexpr int kInputSize = 416;
    static_assert(kInputSize == Safety::MODEL_INPUT_SIZE, "Safety::MODEL_INPUT_SIZE must stay synced with 416");
    float lbScale = (std::min)((float)kInputSize / (float)rawCrop.cols, (float)kInputSize / (float)rawCrop.rows);
    int nw = (std::max)(1, (int)std::lround(rawCrop.cols * lbScale));
    int nh = (std::max)(1, (int)std::lround(rawCrop.rows * lbScale));
    int dx = (kInputSize - nw) / 2;
    int dy = (kInputSize - nh) / 2;

    cv::Mat resized;
    cv::resize(rawCrop, resized, cv::Size(nw, nh), 0, 0, cv::INTER_LINEAR);
    cv::Mat crop(kInputSize, kInputSize, CV_8UC3, cv::Scalar(114, 114, 114));
    resized.copyTo(crop(cv::Rect(dx, dy, nw, nh)));

    cv::Mat blob = cv::dnn::blobFromImage(crop, 1/255.0, cv::Size(416, 416), cv::Scalar(0,0,0), true, false);
    m_yoloNet.setInput(blob);
    std::vector<cv::Mat> outs;
    try {
        m_yoloNet.forward(outs, m_yoloNet.getUnconnectedOutLayersNames());

        if (!outs.empty()) {
            cv::Mat preds = outs[0]; // [1, 84, 8400]
            if (preds.dims == 3) {
                cv::Mat reshaped(preds.size[1], preds.size[2], CV_32F, preds.ptr<float>());
                cv::Mat transposed = reshaped.t(); // Now [8400, 84]

                const int numClasses = transposed.cols - 4;

                std::vector<cv::Rect> candBoxes;
                std::vector<cv::Rect> classAwareNmsBoxes;
                std::vector<float> candScores;
                std::vector<int> candClassIds;
                const int maxOffsetStride = (std::max)(frame.cols, frame.rows) + 128;

                float* data = (float*)transposed.data;
                for (int j = 0; j < transposed.rows; ++j, data += transposed.cols) {
                    int bestClass = -1;
                    float bestScore = 0.0f;
                    for (int c = 0; c < numClasses; ++c) {
                        float s = data[4 + c];
                        if (s > bestScore) { bestScore = s; bestClass = c; }
                    }

                    if (bestScore > Safety::YOLO_CONFIDENCE_THRESHOLD && bestClass >= 0) {
                        // Undo 416x416 letterbox padding and scale back onto ROI/frame coordinates.
                        float x1f = ((data[0] - data[2] * 0.5f - (float)dx) / lbScale) + (float)roi.x;
                        float y1f = ((data[1] - data[3] * 0.5f - (float)dy) / lbScale) + (float)roi.y;
                        float x2f = ((data[0] + data[2] * 0.5f - (float)dx) / lbScale) + (float)roi.x;
                        float y2f = ((data[1] + data[3] * 0.5f - (float)dy) / lbScale) + (float)roi.y;

                        int left   = (int)std::floor((std::max)(0.0f, x1f));
                        int top    = (int)std::floor((std::max)(0.0f, y1f));
                        int right  = (int)std::ceil((std::min)((float)frame.cols, x2f));
                        int bottom = (int)std::ceil((std::min)((float)frame.rows, y2f));
                        if (right - left <= 1 || bottom - top <= 1) continue;

                        cv::Rect rawRect(left, top, right - left, bottom - top);
                        candBoxes.push_back(rawRect);
                        // Offset by class ID * stride so OpenCV NMS runs per-class cleanly
                        classAwareNmsBoxes.push_back(cv::Rect(
                            left + bestClass * maxOffsetStride,
                            top + bestClass * maxOffsetStride,
                            rawRect.width,
                            rawRect.height
                        ));
                        candScores.push_back(bestScore);
                        candClassIds.push_back(bestClass);
                    }
                }

                std::vector<int> keep;
                if (!candBoxes.empty()) {
                    cv::dnn::NMSBoxes(classAwareNmsBoxes, candScores,
                                      Safety::YOLO_CONFIDENCE_THRESHOLD,
                                      Safety::YOLO_NMS_IOU_THRESHOLD, keep);
                }
                for (int idx : keep) {
                    cv::Rect clamped = candBoxes[idx] & cv::Rect(0, 0, frame.cols, frame.rows);
                    if (clamped.area() <= 0) continue;
                    outDetections.push_back({
                        clamped,
                        CocoLabel(candClassIds[idx]),
                        candScores[idx],
                        false
                    });
                }
            }
        }
    } catch (const cv::Exception& e) {
        std::cerr << "[VISION ERROR] YOLO forward failed: " << e.what() << ". Falling back to HOG/Haar." << std::endl;
        m_yoloLoaded = false;
    }
}

std::vector<HybridDetection> HybridVisionEngine::DetectFrame(cv::Mat& frame, bool enableMOG2Motion) {
    std::vector<HybridDetection> results;
    if (frame.empty()) return results;
    m_frameCounter++;

    // Pre-process: Light Gaussian smoothing (3x3) keeps distant human edges crisp while reducing grain
    cv::Mat denoised;
    cv::GaussianBlur(frame, denoised, cv::Size(3, 3), 0.8);

    std::vector<HybridDetection> rawDetections;

    // Feature 15 & 16: Solid-State LiDAR & Ultrasonic Fusion API Stub
    // Mocks reading a hardware serial port for direct depth map overrides
    bool hardwareDepthAvailable = false;
    float hardwareDepthZ = 0.0f;
    // In production, read from /dev/ttyUSB0 or COM3:
    // if (hardware_serial.available()) { hardwareDepthZ = hardware_serial.read(); hardwareDepthAvailable = true; }

    // Feature 23: Foveated AI Inference (MOG2 motion crops + periodic full-frame scan)
    // 1. Accelerated GPU runs full-frame YOLO directly every frame; CPU runs MOG2 + burst full-frame
    if (m_yoloLoaded && m_yoloAccelerated) {
        RunYoloOnRegion(frame, cv::Rect(0, 0, frame.cols, frame.rows), rawDetections);
    } else if (m_yoloLoaded && enableMOG2Motion) {
        cv::Mat fgMask, kernel;
        m_mog2->apply(denoised, fgMask, 0.001);
        kernel = cv::getStructuringElement(cv::MORPH_ELLIPSE, cv::Size(11, 11));
        cv::morphologyEx(fgMask, fgMask, cv::MORPH_OPEN, kernel);
        cv::morphologyEx(fgMask, fgMask, cv::MORPH_CLOSE, kernel);

        std::vector<std::vector<cv::Point>> contours;
        cv::findContours(fgMask, contours, cv::RETR_EXTERNAL, cv::CHAIN_APPROX_SIMPLE);

        for (const auto& cnt : contours) {
            if (cv::contourArea(cnt) < 5000.0) continue; // Ignore tiny motion
            
            cv::Rect roi = cv::boundingRect(cnt);
            // Pad ROI slightly and clamp safely to frame bounds using intersection
            roi.x -= 20;
            roi.y -= 20;
            roi.width += 40;
            roi.height += 40;
            roi = roi & cv::Rect(0, 0, frame.cols, frame.rows);

            if (roi.area() <= 0) continue;

            RunYoloOnRegion(frame, roi, rawDetections);
        }

        // Burst full-frame scan for MIN_HITS_TO_CONFIRM consecutive frames so stationary
        // obstacles actually confirm instead of being dropped after 5 missed frames.
        const int periodicPhase = (m_frameCounter - 1) % Safety::FULL_FRAME_SAFETY_SCAN_INTERVAL_FRAMES;
        if (m_frameCounter <= Safety::MIN_HITS_TO_CONFIRM || periodicPhase < Safety::MIN_HITS_TO_CONFIRM) {
            RunYoloOnRegion(frame, cv::Rect(0, 0, frame.cols, frame.rows), rawDetections);
        }
    } else {
        // Fallback to HOG/Haar if YOLO isn't loaded
        // 1A. HOG Full-Body / Pedestrian Detection (High SVM weight threshold >=1.35 rejects smartphones & furniture)
        std::vector<cv::Rect> pedestrians;
        std::vector<double> weights;
        try {
            m_hogPeopleDetector.detectMultiScale(denoised, pedestrians, weights, 0.45, cv::Size(8, 8), cv::Size(32, 32), 1.08, 3, false);
            for (size_t i = 0; i < pedestrians.size(); ++i) {
                // Industry SVM confidence threshold ensures only true humans are labeled "Person Ahead"
                if (weights[i] >= Safety::HOG_SVM_THRESHOLD && pedestrians[i].height >= (pedestrians[i].width * 1.25f) && pedestrians[i].width >= 50) {
                    rawDetections.push_back({ pedestrians[i], "Person Ahead", (float)weights[i], false });
                }
            }
        } catch (const cv::Exception& e) {
            std::cerr << "[VISION ERROR] HOG forward failed: " << e.what() << std::endl;
        }

        // 1B. Multi-Scale Face Detection (Strict minNeighbors=12 & minSize=55x55 eliminates phone camera lenses)
        if (m_classifierLoaded) {
            cv::Mat gray;
            cv::cvtColor(denoised, gray, cv::COLOR_BGR2GRAY);
            cv::equalizeHist(gray, gray);

            std::vector<cv::Rect> faces;
            try {
                m_personClassifier.detectMultiScale(gray, faces, 1.15, 12, 0, cv::Size(55, 55));
                for (const auto& faceRect : faces) {
                    int expandY = (std::min)(frame.rows - (faceRect.y + faceRect.height), faceRect.height * 2);
                    cv::Rect personBox(faceRect.x, faceRect.y, faceRect.width, faceRect.height + expandY);
                    rawDetections.push_back({ personBox, "Person Ahead", 0.96f, false });
                }
            } catch (const cv::Exception& e) {
                std::cerr << "[VISION ERROR] Haar forward failed: " << e.what() << std::endl;
            }
        }
    }

    // Feature 26: Topographical Surface Segmentation & Feature 27: Negative Obstacle Detection
    // 2A & 2B. Heuristic ground FloodFill/Sobel alerts (opt-in via ENABLE_HEURISTIC_GROUND_ALERTS=1;
    // disabled by default to prevent false STOP alarms on patterned flooring/curb shadows).
    const char* heuristicEnv = std::getenv("ENABLE_HEURISTIC_GROUND_ALERTS");
    const bool enableGroundHeuristics = (heuristicEnv != nullptr && std::string(heuristicEnv) == "1");
    if (enableGroundHeuristics) {
        cv::Mat hsv;
        cv::cvtColor(frame, hsv, cv::COLOR_BGR2HSV);
        cv::Mat topoMask = cv::Mat::zeros(hsv.rows + 2, hsv.cols + 2, CV_8UC1);
        cv::Point seed(frame.cols / 2, frame.rows - 10);
        cv::floodFill(hsv, topoMask, seed, cv::Scalar(255, 255, 255), 0, cv::Scalar(10, 30, 30), cv::Scalar(10, 30, 30), 4 | (255 << 8) | cv::FLOODFILL_MASK_ONLY);

        int floorArea = cv::countNonZero(topoMask);
        int totalArea = frame.cols * frame.rows;
        if ((float)floorArea / totalArea < 0.10f) {
            rawDetections.push_back({ cv::Rect(0, frame.rows/2, frame.cols, frame.rows/2), "Path Obscured", 0.90f, true });
        }

        // Feature 27: Negative Obstacle Detection (Sobel Y-gradient drop-off contour scan)
        cv::Mat gray_for_drops, gradY;
        cv::cvtColor(frame, gray_for_drops, cv::COLOR_BGR2GRAY);
        cv::Sobel(gray_for_drops, gradY, CV_16S, 0, 1, 3);
        cv::Mat absGradY;
        cv::convertScaleAbs(gradY, absGradY);
        cv::Mat dropMask;
        cv::threshold(absGradY, dropMask, 100, 255, cv::THRESH_BINARY);
        std::vector<std::vector<cv::Point>> dropContours;
        cv::findContours(dropMask, dropContours, cv::RETR_EXTERNAL, cv::CHAIN_APPROX_SIMPLE);
        for (const auto& cnt : dropContours) {
            if (cv::contourArea(cnt) > 2000.0) {
                cv::Rect dropRect = cv::boundingRect(cnt);
                if (dropRect.y > frame.rows / 2) {
                    rawDetections.push_back({ dropRect, "Negative Obstacle (Drop-off)", 0.85f, true });
                }
            }
        }
    }

    // 2C. Feature 15, 16, 25, 28 & 29: Semantic Size Constancy, Overhangs & Reflection Rejection
    std::vector<HybridDetection> filteredDetections;
    for (auto& det : rawDetections) {
        // Feature 15 & 16: Hardware Depth Override
        float estimatedDepthZ = 3.0f; 
        
        if (hardwareDepthAvailable) {
            estimatedDepthZ = hardwareDepthZ;
        } else {
            // Feature 25: Semantic Size Constancy (Fallback if LiDAR fails)
            // Estimate depth by comparing bounding box size to known real-world semantic anchors using true focal length.
            // BUG-31 follow-on: the YOLO branch now emits the COCO label "person", so this anchor
            // must accept both spellings or every YOLO-detected human falls through to the crude
            // "height > 100px ? 1.5m" default below.
            if (det.label == "Person Ahead" || det.label == "person") {
                float aspect = (float)det.bbox.height / (float)std::max(1, det.bbox.width);
                float assumedHeight = (aspect < 2.0f) ? 1.2f : 1.7f;
                estimatedDepthZ = (m_focalLength * assumedHeight) / (float)std::max(1, det.bbox.height);
            } else if (det.label == "door" || det.label == "doorway") {
                estimatedDepthZ = (m_focalLength * 2.1f) / (float)std::max(1, det.bbox.height);
            } else if (det.label == "car" || det.label == "bus" || det.label == "truck") {
                estimatedDepthZ = (m_focalLength * 1.5f) / (float)std::max(1, det.bbox.height);
            } else {
                if (det.bbox.height > 100) estimatedDepthZ = 1.5f;
            }
        }
        
        // Feature 28: Overhang Detection
        if ((det.bbox.y + det.bbox.height) < (frame.rows * 0.35) && estimatedDepthZ < 2.5f) {
            det.label = "Overhang Hazard (Head-Level)";
        }
        
        // Feature 29: Physics-Aware Reflection Rejection
        // If a detection is in the bottom 20% of the screen, its aspect ratio is inverted (height > width),
        // and confidence is moderate, it's likely a reflection on a wet floor. Reject it.
        float aspectRatio = (float)det.bbox.height / (float)std::max(1, det.bbox.width);
        if (det.bbox.y > (frame.rows * 0.80) && aspectRatio > 1.2f && det.confidence < 0.85f) {
            continue; // Skip this detection
        }
        
        filteredDetections.push_back(det);
    }
    rawDetections = filteredDetections;

    // 3. Industry Non-Maximum Suppression (NMS) & Containment Deduplication
    // Eliminates duplicate boxes (#193 & #194) and merges overlapping detections into single clean boxes
    for (const auto& det : rawDetections) {
        bool isDuplicate = false;
        for (auto& existing : results) {
            cv::Rect inter = det.bbox & existing.bbox;
            if (inter.area() <= 0) continue;

            float iou = (float)inter.area() / (float)(std::max)(1, det.bbox.area() + existing.bbox.area() - inter.area());
            float containmentDet = (float)inter.area() / (float)(std::max)(1, det.bbox.area());
            float containmentExisting = (float)inter.area() / (float)(std::max)(1, existing.bbox.area());

            // Merge if overlap > 25% or one box is inside another (> 55% containment)
            if (iou > 0.25f || containmentDet > 0.55f || containmentExisting > 0.55f) {
                isDuplicate = true;
                // Keep larger bounding box covering the full person
                if (det.bbox.area() > existing.bbox.area()) {
                    existing.bbox = det.bbox;
                    // BUG-34 fix: the label used to be reassigned alongside the geometry, so the
                    // merged box inherited the label of whichever candidate was *bigger* rather
                    // than whichever the network was more confident about. A low-confidence large
                    // box could relabel a high-confidence small one — e.g. rewriting a confident
                    // "person" as "bus", which then drives the wrong assumed height in
                    // KinematicsEngine and the wrong semantic mass in Julia. Geometry follows the
                    // larger box; identity follows the more confident detection.
                    if (det.confidence > existing.confidence) {
                        existing.label = det.label;
                    }
                }
                existing.confidence = (std::max)(existing.confidence, det.confidence);
                break;
            }
        }
        if (!isDuplicate) {
            results.push_back(det);
        }
    }

    // 4. Feature 98: Privacy-Preserving Face Blurring (Edge Level)
    // BUG-33 fix: this matched the literal strings "Person Ahead" and "YOLO Threat". Now that the
    // YOLO branch emits real COCO labels (BUG-31), "YOLO Threat" no longer exists — leaving this
    // check matching nothing on the YOLO path and silently disabling bystander face blurring in
    // privacy mode, the exact scenario privacy mode exists for. Matched on the person class itself.
    if (m_privacyMode) {
        for (const auto& det : results) {
            if (det.label == "Person Ahead" || det.label == "person") {
                cv::Rect safeRect = det.bbox & cv::Rect(0, 0, frame.cols, frame.rows);
                if (safeRect.area() > 0) {
                    cv::Mat roi = frame(safeRect);
                    // Aggressive 51x51 Gaussian blur permanently scrubs identity data in-place
                    cv::GaussianBlur(roi, roi, cv::Size(51, 51), 0);
                }
            }
        }
    }

    return results;
}
