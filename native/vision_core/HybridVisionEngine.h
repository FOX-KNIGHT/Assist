// HybridVisionEngine.h - Hybrid YOLO Deep Learning + Adaptive MOG2 Motion Detector
// BlindAssistant VC++ - Assistive Vision & Navigation Platform

#pragma once
#include <opencv2/opencv.hpp>
#include <opencv2/dnn.hpp>
#include <opencv2/objdetect.hpp>
#ifdef __has_include
#  if __has_include(<opencv2/xobjdetect.hpp>)
#    include <opencv2/xobjdetect.hpp>
#  endif
#endif
#include <vector>
#include <string>
#include <map>

struct HybridDetection {
    cv::Rect bbox;
    std::string label;
    float confidence;
    bool isUnknownHazard; // True if detected via MOG2 motion outside semantic vocabulary
};

// Resolves the repository models/ directory relative to the loaded binary/module on all OSes.
std::string GetModelsDir();

class HybridVisionEngine {
public:
    HybridVisionEngine();

    std::vector<HybridDetection> DetectFrame(cv::Mat& frame, bool enableMOG2Motion = true);

    void SetPrivacyMode(bool enable) { m_privacyMode = enable; }
    void SetCameraIntrinsics(float focalLengthPx) { if (focalLengthPx > 0.0f) m_focalLength = focalLengthPx; }
    float GetFocalLength() const { return m_focalLength; }
    bool GetIntrinsics(float& fx, float& fy, float& cx, bool& hasReal) const {
        fx = m_fx;
        fy = m_fy;
        cx = m_cx;
        hasReal = m_hasRealIntrinsics;
        return m_hasRealIntrinsics;
    }
    bool IsHardwareAccelerated() const { return m_yoloAccelerated; }
    bool IsYoloLoaded() const { return m_yoloLoaded; }

private:
    bool m_privacyMode = false;
    cv::Ptr<cv::BackgroundSubtractorMOG2> m_mog2;
    cv::CascadeClassifier m_personClassifier;
    cv::HOGDescriptor m_hogPeopleDetector;
    bool m_classifierLoaded;
    
    // Deep Learning YOLO Network
    cv::dnn::Net m_yoloNet;
    bool m_yoloLoaded;
    bool m_yoloAccelerated = false;
    std::vector<std::string> m_yoloClasses;

    // Runs YOLO on one region of `frame` (a motion crop, or the full frame for the periodic
    // safety-net scan below) and appends decoded, NMS-filtered detections to outDetections.
    // Shared by both callers so the tensor-decode logic exists in exactly one place.
    void RunYoloOnRegion(cv::Mat& frame, const cv::Rect& roi, std::vector<HybridDetection>& outDetections);

    // Deep-scan fix: counts frames processed so DetectFrame can run a periodic full-frame YOLO
    // safety-net pass (see Safety::FULL_FRAME_SAFETY_SCAN_INTERVAL_FRAMES) alongside the
    // motion-gated one, catching stationary hazards MOG2 has absorbed into its background model.
    int m_frameCounter = 0;
    
    // Simple IoU Tracker
    int m_nextTrackId;
    std::map<int, cv::Rect> m_tracks;

    // Temporal Optical Flow & Floor Clearance tracking for precision wearable navigation
    cv::Mat m_prevGray;
    std::vector<cv::Point2f> m_prevPoints;

    float m_focalLength;
    float m_fx = 0.0f;
    float m_fy = 0.0f;
    float m_cx = 0.0f;
    bool m_hasRealIntrinsics = false;
};
