#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "HybridVisionEngine.h"
#include "KalmanTracker.h"
#include "KinematicsEngine.h"
#include "SafetyConstants.h"
#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <mutex>
#include <opencv2/opencv.hpp>
#include <opencv2/objdetect.hpp>
#include <string>
#include <vector>

namespace py = pybind11;

extern std::string GetModelsDir();

class BlindVisionWrapper {
    HybridVisionEngine engine;
    KalmanTracker tracker;
    KinematicsEngine kinEngine;
    cv::CascadeClassifier faceCascade;
    std::mutex m_mutex;
    bool m_privacyMode = false;
    bool m_drawBoxes = true;
public:
    BlindVisionWrapper() : tracker(6, Safety::IOU_THRESHOLD), kinEngine(Safety::DEFAULT_FOCAL_LENGTH_PX, Safety::DEFAULT_FRAME_WIDTH) {
        std::string modelsDir = GetModelsDir();
        faceCascade.load(modelsDir + "/haarcascade_frontalface_default.xml");
        const char* privEnv = std::getenv("PRIVACY_MODE");
        m_privacyMode = (privEnv && std::string(privEnv) == "1");
        engine.SetPrivacyMode(m_privacyMode);
        const char* drawEnv = std::getenv("DRAW_DETECTION_BOXES");
        m_drawBoxes = !(drawEnv && std::string(drawEnv) == "0");
    }

    void set_intrinsics(float fx, float fy, float cx, int frame_width) {
        std::lock_guard<std::mutex> lock(m_mutex);
        if (fx <= 0.0f || fy <= 0.0f) return;
        kinEngine.SetIntrinsics(fx, fy, cx, (float)(std::max)(1, frame_width));
        engine.SetCameraIntrinsics(fy);
    }

    void set_privacy_mode(bool enabled) {
        std::lock_guard<std::mutex> lock(m_mutex);
        m_privacyMode = enabled;
        engine.SetPrivacyMode(enabled);
    }

    std::string backend_name() {
        std::lock_guard<std::mutex> lock(m_mutex);
        return engine.IsHardwareAccelerated() ? "Hardware-Accelerated" : "CPU-Fallback";
    }

    py::tuple process_frame(py::bytes frame_bytes, float dt_seconds) {
        char* buf_ptr = nullptr;
        Py_ssize_t buf_len = 0;
        if (PYBIND11_BYTES_AS_STRING_AND_SIZE(frame_bytes.ptr(), &buf_ptr, &buf_len) != 0 || !buf_ptr || buf_len <= 0) {
            return py::make_tuple(py::list(), frame_bytes);
        }
        std::vector<uchar> data(reinterpret_cast<const uchar*>(buf_ptr), reinterpret_cast<const uchar*>(buf_ptr) + buf_len);

        cv::Mat frame;
        std::vector<TrackedObstacle> tracked_obs;
        std::string backend;
        bool hasRealIntrinsics = false;
        std::vector<uchar> out_buf;
        bool encoded = false;

        {
            py::gil_scoped_release release;
            std::lock_guard<std::mutex> lock(m_mutex);

            frame = cv::imdecode(data, cv::IMREAD_COLOR);
            if (!frame.empty()) {
                kinEngine.SetFrameWidth((float)frame.cols);
                auto detections = engine.DetectFrame(frame, true);

                std::vector<cv::Rect> bboxes;
                std::vector<std::string> labels;
                std::vector<float> confs;
                bboxes.reserve(detections.size());
                labels.reserve(detections.size());
                confs.reserve(detections.size());
                for (const auto& det : detections) {
                    bboxes.push_back(det.bbox);
                    labels.push_back(det.label);
                    confs.push_back(det.confidence);
                }

                tracked_obs = tracker.UpdateTracks(bboxes, labels, confs, dt_seconds, kinEngine);
                backend = engine.IsHardwareAccelerated() ? "Hardware-Accelerated" : "CPU-Fallback";
                hasRealIntrinsics = kinEngine.HasRealIntrinsics();

                bool needEncode = false;
                if (m_privacyMode) {
                    for (const auto& obs : tracked_obs) {
                        if (obs.label == "Person Ahead" || obs.label == "person") {
                            cv::Rect safeFace = obs.bbox & cv::Rect(0, 0, frame.cols, frame.rows);
                            if (safeFace.area() > 0) {
                                cv::GaussianBlur(frame(safeFace), frame(safeFace), cv::Size(51, 51), 0);
                                needEncode = true;
                            }
                        }
                    }
                    if (!faceCascade.empty()) {
                        std::vector<cv::Rect> faces;
                        cv::Mat gray;
                        cv::cvtColor(frame, gray, cv::COLOR_BGR2GRAY);
                        cv::equalizeHist(gray, gray);
                        faceCascade.detectMultiScale(gray, faces, 1.1, 4, 0, cv::Size(30, 30));
                        for (const auto& face : faces) {
                            cv::Rect safeFace = face & cv::Rect(0, 0, frame.cols, frame.rows);
                            if (safeFace.area() <= 0) continue;
                            cv::GaussianBlur(frame(safeFace), frame(safeFace), cv::Size(51, 51), 0);
                            needEncode = true;
                        }
                    }
                }

                if (m_drawBoxes && !tracked_obs.empty()) {
                    for (const auto& obs : tracked_obs) {
                        cv::rectangle(frame, obs.bbox, obs.color, 1 + static_cast<int>(obs.threatLevel));
                    }
                    needEncode = true;
                }

                if (needEncode) {
                    static const int jpeg_quality = []() {
                        const char* env = std::getenv("JPEG_REENCODE_QUALITY");
                        if (env) {
                            int v = std::atoi(env);
                            if (v >= 1 && v <= 100) return v;
                        }
                        return 95;
                    }();
                    cv::imencode(".jpg", frame, out_buf,
                                 {cv::IMWRITE_JPEG_QUALITY, jpeg_quality,
                                  cv::IMWRITE_JPEG_OPTIMIZE, 1});
                    encoded = !out_buf.empty();
                }
            }
        }

        py::list results;
        if (frame.empty()) return py::make_tuple(results, frame_bytes);

        for (const auto& obs : tracked_obs) {
            const bool hKnown = KinematicsEngine::IsHeightKnown(obs.label);
            const float speedMps = std::hypot(obs.kinematics.velocityX, obs.kinematics.velocityZ);

            py::dict py_obs;
            py_obs["id"] = obs.id;
            py_obs["track_id"] = obs.id;
            py_obs["label"] = obs.label;
            py_obs["x"] = obs.bbox.x;
            py_obs["y"] = obs.bbox.y;
            py_obs["width"] = obs.bbox.width;
            py_obs["height"] = obs.bbox.height;
            py_obs["confidence"] = obs.confidence;
            py_obs["velocity"] = py::make_tuple(obs.kinematics.velocityX, 0.0f, obs.kinematics.velocityZ);
            py_obs["lateral_velocity"] = obs.kinematics.velocityX;
            py_obs["speed"] = speedMps;
            py_obs["hazard_level"] = static_cast<int>(obs.threatLevel);
            py_obs["time_to_collision"] = obs.kinematics.timeToCollision;
            py_obs["ttc_s"] = obs.kinematics.timeToCollision;
            py_obs["mass"] = KinematicsEngine::EstimateDynamicMass(obs.label);
            py_obs["depth_m"] = obs.kinematics.depthZ;
            py_obs["lateral_m"] = obs.kinematics.lateralX;
            py_obs["depth_from_real_intrinsics"] = hasRealIntrinsics;
            py_obs["depth_from_assumed_height"] = !hKnown;
            py_obs["depth_is_trustworthy"] = hKnown;
            py_obs["depth_is_relative"] = false;
            py_obs["backend"] = backend;

            results.append(py_obs);
        }

        if (encoded) {
            return py::make_tuple(results, py::bytes(reinterpret_cast<const char*>(out_buf.data()), out_buf.size()));
        }
        return py::make_tuple(results, frame_bytes);
    }
};

PYBIND11_MODULE(blind_vision, m) {
    m.doc() = "BlindAssistant C++ Vision Core pybind11 module";
    py::class_<BlindVisionWrapper>(m, "BlindVisionWrapper")
        .def(py::init<>())
        .def("process_frame", &BlindVisionWrapper::process_frame, "Processes raw camera bytes and returns detections")
        .def("set_intrinsics", &BlindVisionWrapper::set_intrinsics, "Sets camera calibration fx, fy, cx, frame_width")
        .def("set_privacy_mode", &BlindVisionWrapper::set_privacy_mode, "Enables or disables privacy face blurring")
        .def("backend_name", &BlindVisionWrapper::backend_name, "Returns active C++ acceleration backend name");
}
