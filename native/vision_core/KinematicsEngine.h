// KinematicsEngine.h - Monocular 3D Kinematics & Depth Estimation
// BlindAssistant VC++ - Assistive Vision & Navigation Platform

#pragma once
#include <opencv2/opencv.hpp>
#include <string>
#include "SafetyConstants.h"

struct KinematicState {
    // Deep-scan fix: this struct had no default member initializers, so a plain
    // `KinematicState kinematics;` (as in TrackedObstacle below) left every field indeterminate.
    // cppcheck correctly flags KalmanTracker.cpp:187's push_back as reading uninitialized
    // obs.kinematics/obs.threatLevel — true today, and only harmless because Step 4 a few lines
    // later happens to overwrite both before UpdateTracks returns. That ordering is exactly the
    // kind of thing one future refactor (an early return, a log line, a reordering) breaks
    // silently. Zero is a safe, inert default for all of these (0 velocity/distance triggers no
    // alarm on its own).
    float depthZ = 0.0f;          // Distance ahead in meters
    float lateralX = 0.0f;        // Horizontal lateral offset in meters (- left, + right)
    float velocityX = 0.0f;       // Horizontal velocity m/s
    float velocityZ = 0.0f;       // Approach/receding velocity m/s (- is approaching)
    float timeToCollision = 99.9f; // Seconds until impact (< 0 or > 99.0 means safe)
    bool isCollisionHazard = false;// True if TTC < 2.5 seconds
};

class KinematicsEngine {
public:
    KinematicsEngine(float focalLengthPx = Safety::DEFAULT_FOCAL_LENGTH_PX, float frameWidth = Safety::DEFAULT_FRAME_WIDTH);

    void SetIntrinsics(float focalLengthPx, float frameWidth);
    void SetIntrinsics(float fx, float fy, float cx, float frameWidth);
    void SetFrameWidth(float frameWidth);
    bool HasRealIntrinsics() const { return m_hasRealIntrinsics; }
    float GetFocalLengthX() const { return m_focalLengthXPx; }
    float GetFocalLengthY() const { return m_focalLengthYPx; }
    float GetPrincipalX() const { return m_frameCenterXPx; }
    int GetFrameWidth() const { return (int)m_frameWidth; }

    KinematicState EstimateMonocularHeuristicKinematics(const cv::Rect& currBox, const cv::Rect& prevBox,
                                                      float dtSeconds, const std::string& label = "Person Ahead");

    static Safety::PhysicalPrior LookupPhysicalPrior(const std::string& label);
    static bool IsHeightKnown(const std::string& label);
    static float EstimateDynamicMass(const std::string& label);
    static std::string FormatTTC(float ttc);

private:
    float m_focalLengthXPx;
    float m_focalLengthYPx;
    float m_frameCenterXPx;
    float m_frameWidth;
    bool m_hasRealIntrinsics = false;
};
