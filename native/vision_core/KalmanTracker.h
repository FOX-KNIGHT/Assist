// KalmanTracker.h - 7-State Linear Kalman Filter & Tracking Implementation
// BlindAssistant VC++ - Assistive Vision & Navigation Platform

#pragma once
#include <opencv2/opencv.hpp>
#include <opencv2/video/tracking.hpp>
#include "KinematicsEngine.h"
#include <vector>
#include <string>
#include "SafetyConstants.h"

enum class ThreatLevel {
    LOW = 0,
    MEDIUM = 1,
    HIGH = 2,
    CRITICAL = 3
};

struct TrackedObstacle {
    int id;
    std::string label;
    cv::Rect bbox;
    cv::Rect prevBbox;
    cv::Scalar color;
    KinematicState kinematics;
    // Deep-scan fix: paired with the KinematicState default-init above. CRITICAL (not LOW) is
    // deliberate — this is a "not yet classified" sentinel, not a real assessment. Step 4 of
    // UpdateTracks always overwrites it with a real EvaluateThreat() result before the function
    // returns, so this value is never actually seen in the normal path; it exists purely so that
    // if a future code path ever reads it before that happens, the system fails toward "treat
    // this as dangerous until proven otherwise" rather than toward a false "confirmed safe" —
    // the same fail-cautious default used throughout this codebase's other error paths.
    ThreatLevel threatLevel = ThreatLevel::CRITICAL;
    float confidence;
    int missedFrames;
    int totalTrackedFrames;
    cv::KalmanFilter kf;

    cv::Point GetCenter() const {
        return cv::Point(bbox.x + bbox.width / 2, bbox.y + bbox.height / 2);
    }
};

class KalmanTracker {
public:
    KalmanTracker(int maxMissedFrames = Safety::MAX_MISSED_FRAMES, float iouThreshold = Safety::IOU_THRESHOLD,
                  int minHitsToConfirm = Safety::MIN_HITS_TO_CONFIRM);

    std::vector<TrackedObstacle> UpdateTracks(const std::vector<cv::Rect>& detections,
                                              const std::vector<std::string>& labels,
                                              const std::vector<float>& confidences,
                                              float dtSeconds,
                                              KinematicsEngine& kinEngine);

    static float CalculateIoU(const cv::Rect& a, const cv::Rect& b);
    static ThreatLevel EvaluateThreat(const KinematicState& kin, const cv::Rect& box, int frameWidth, bool depthTrustworthy = true);

private:
    cv::KalmanFilter CreateKalmanFilter7(const cv::Rect& initBox);
    cv::Rect PredictKalmanBox(TrackedObstacle& obs);
    void CorrectKalmanBox(TrackedObstacle& obs, const cv::Rect& measBox);

    int m_nextTrackId;
    int m_maxMissedFrames;
    float m_iouThreshold;
    int m_minHitsToConfirm;
    std::vector<TrackedObstacle> m_activeTracks;
};
