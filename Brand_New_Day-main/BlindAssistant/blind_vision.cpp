#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "HybridVisionEngine.h"
#include "KalmanTracker.h"
#include "KinematicsEngine.h"
#include "SafetyConstants.h"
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
public:
    BlindVisionWrapper() : tracker(6, 0.25f), kinEngine(Safety::DEFAULT_FOCAL_LENGTH_PX, Safety::DEFAULT_FRAME_WIDTH) {
        std::string modelsDir = GetModelsDir();
        faceCascade.load(modelsDir + "/haarcascade_frontalface_default.xml");
    }

    py::tuple process_frame(py::bytes frame_bytes, float dt_seconds) {
        std::string bytes_str = frame_bytes;
        std::vector<uchar> data(bytes_str.begin(), bytes_str.end());
        
        cv::Mat frame;
        std::vector<HybridDetection> detections;

        // Zero-copy decoding directly in C++, release GIL for heavy inference
        {
            py::gil_scoped_release release;
            frame = cv::imdecode(data, cv::IMREAD_COLOR);
            
            if (!frame.empty()) {
                // BUG-36 fix: the Gaussian face blur used to run BEFORE DetectFrame, in-place on the
                // same cv::Mat. Detection therefore operated on an image whose faces had already
                // been destroyed with a 51x51 kernel — degrading exactly the class the system most
                // needs to get right. HOG full-body scoring and the Haar face cascade inside
                // DetectFrame both lost their strongest features, and YOLO's "person" confidence
                // dropped for no safety benefit: the blur exists to protect the *outbound* frame,
                // not the inference input. Detect on the clean frame, then scrub for transmission.
                detections = engine.DetectFrame(frame, true);

                // Phase 2: Privacy-Preserving Face Blurring (applied to the outgoing frame only)
                if (!faceCascade.empty()) {
                    std::vector<cv::Rect> faces;
                    cv::Mat gray;
                    cv::cvtColor(frame, gray, cv::COLOR_BGR2GRAY);
                    cv::equalizeHist(gray, gray);
                    faceCascade.detectMultiScale(gray, faces, 1.1, 4, 0, cv::Size(30, 30));
                    for (const auto& face : faces) {
                        cv::Rect safeFace = face & cv::Rect(0, 0, frame.cols, frame.rows);
                        if (safeFace.area() <= 0) continue;
                        cv::Mat roi = frame(safeFace);
                        cv::GaussianBlur(roi, roi, cv::Size(51, 51), 0);
                    }
                }
            }
        }
        
        py::list results;
        if(frame.empty()) return py::make_tuple(results, frame_bytes);
        
        std::vector<cv::Rect> bboxes;
        std::vector<std::string> labels;
        std::vector<float> confs;
        for (const auto& det : detections) {
            bboxes.push_back(det.bbox);
            labels.push_back(det.label);
            confs.push_back(det.confidence);
        }

        auto tracked_obs = tracker.UpdateTracks(bboxes, labels, confs, dt_seconds, kinEngine);
        
        for (const auto& obs : tracked_obs) {
            py::dict py_obs;
            py_obs["id"] = obs.id;
            py_obs["label"] = obs.label;
            py_obs["x"] = obs.bbox.x;
            py_obs["y"] = obs.bbox.y;
            py_obs["width"] = obs.bbox.width;
            py_obs["height"] = obs.bbox.height;
            py_obs["confidence"] = obs.confidence;
            py_obs["velocity"] = py::make_tuple(obs.kinematics.velocityX, 0.0f, obs.kinematics.velocityZ);
            py_obs["hazard_level"] = static_cast<int>(obs.threatLevel);
            py_obs["time_to_collision"] = obs.kinematics.timeToCollision;
            py_obs["mass"] = kinEngine.EstimateDynamicMass(obs.label);
            // BUG-24 follow-on: the tracker computes monocular depth and lateral offset every
            // frame, but neither crossed the pybind boundary. Python had no distance to send to the
            // Julia physics tier and was reverse-deriving one from time_to_collision, so real depth
            // is now published. Both are metres in the camera frame (+X right, +Z forward).
            py_obs["depth_m"] = obs.kinematics.depthZ;
            py_obs["lateral_m"] = obs.kinematics.lateralX;
            
            // Phase 2: Add flag if this came from CUDA Deep Learning vs CPU Fallback
            py_obs["backend"] = engine.IsHardwareAccelerated() ? "Hardware-Accelerated" : "CPU-Fallback"; 
            
            results.append(py_obs);
        }
        
        // VIDEO-03. This re-encode is the second lossy pass over an image the phone already
        // encoded at quality 85, and it ran at OpenCV's unstated default. Re-encoding a lossy
        // image is where the visible 8x8 blocking on the dashboard comes from: the first encoder's
        // quantisation artefacts become signal that the second encoder must spend bits preserving,
        // so the same nominal quality number yields a visibly worse picture each pass.
        //
        // Encoding the re-encode ABOVE the capture quality is the fix — it costs bytes on a
        // loopback/USB hop that has them to spare, and it stops the pipeline from compounding
        // loss on every frame. Env-overridable so a bandwidth-constrained deployment can lower it
        // without a rebuild; the getenv is read once into a function-local static.
        static const int jpeg_quality = []() {
            const char* env = std::getenv("JPEG_REENCODE_QUALITY");
            if (env) {
                int v = std::atoi(env);
                if (v >= 1 && v <= 100) return v;
            }
            return 95;
        }();
        std::vector<uchar> out_buf;
        cv::imencode(".jpg", frame, out_buf,
                     {cv::IMWRITE_JPEG_QUALITY, jpeg_quality,
                      // Progressive + optimised Huffman tables: same decoded image, ~5-8% fewer
                      // bytes, no extra decode cost in any browser. Free bandwidth back.
                      cv::IMWRITE_JPEG_OPTIMIZE, 1});
        std::string out_str(out_buf.begin(), out_buf.end());
        return py::make_tuple(results, py::bytes(out_str));
    }
};

PYBIND11_MODULE(blind_vision, m) {
    m.doc() = "BlindAssistant C++ Vision Core pybind11 module";
    py::class_<BlindVisionWrapper>(m, "BlindVisionWrapper")
        .def(py::init<>())
        .def("process_frame", &BlindVisionWrapper::process_frame, "Processes raw camera bytes and returns detections");
}
