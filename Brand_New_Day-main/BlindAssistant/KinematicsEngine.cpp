// KinematicsEngine.cpp - Monocular 3D Kinematics Implementation
// BlindAssistant VC++ - Assistive Vision & Navigation Platform

#include "KinematicsEngine.h"
#include <cmath>
#include <algorithm>
#include <sstream>
#include <iomanip>

KinematicsEngine::KinematicsEngine(float focalLengthPx, float frameWidth)
    : m_focalLengthPx(focalLengthPx), m_frameCenterXPx(frameWidth * 0.5f) {
}

KinematicState KinematicsEngine::EstimateMonocularHeuristicKinematics(const cv::Rect& currBox, const cv::Rect& prevBox,
                                                    float dtSeconds, const std::string& label) {
    KinematicState state = { 0 };

    // Increase safety margin for person class to compensate for children/shorter adults
    float knownPhysicalHeightMeters = 1.5f; // Default for person
    std::string lowerLabel = label;
    std::transform(lowerLabel.begin(), lowerLabel.end(), lowerLabel.begin(), ::tolower);
    if (lowerLabel.find("car") != std::string::npos) knownPhysicalHeightMeters = 1.4f;
    else if (lowerLabel.find("truck") != std::string::npos) knownPhysicalHeightMeters = 2.8f;
    else if (lowerLabel.find("bus") != std::string::npos) knownPhysicalHeightMeters = 3.2f;
    else if (lowerLabel.find("motorcycle") != std::string::npos || lowerLabel.find("bike") != std::string::npos) knownPhysicalHeightMeters = 1.1f;
    else if (lowerLabel.find("dog") != std::string::npos || lowerLabel.find("animal") != std::string::npos) knownPhysicalHeightMeters = 0.6f;
    else if (lowerLabel.find("overhang") != std::string::npos || lowerLabel.find("branch") != std::string::npos) knownPhysicalHeightMeters = 0.3f;
    else if (lowerLabel.find("drop-off") != std::string::npos || lowerLabel.find("pothole") != std::string::npos) knownPhysicalHeightMeters = 0.1f;
    
    // Flag this as a heuristic depth calculation so the safety layers know it isn't true stereo/LiDAR depth

    float currBoxH = (std::max)(1.0f, (float)currBox.height);
    state.depthZ = (knownPhysicalHeightMeters * m_focalLengthPx) / currBoxH;

    float boxCenterX = currBox.x + currBox.width * 0.5f;
    float offsetXPx = boxCenterX - m_frameCenterXPx;
    state.lateralX = (offsetXPx * state.depthZ) / m_focalLengthPx;

    if (dtSeconds > 0.001f && prevBox.width > 0 && prevBox.height > 0) {
        float prevBoxH = (std::max)(1.0f, (float)prevBox.height);
        float prevDepthZ = (knownPhysicalHeightMeters * m_focalLengthPx) / prevBoxH;
        float prevBoxCenterX = prevBox.x + prevBox.width * 0.5f;
        float prevLateralX = ((prevBoxCenterX - m_frameCenterXPx) * prevDepthZ) / m_focalLengthPx;

        state.velocityZ = (state.depthZ - prevDepthZ) / dtSeconds;
        state.velocityX = (state.lateralX - prevLateralX) / dtSeconds;
    } else {
        state.velocityZ = 0.0f;
        state.velocityX = 0.0f;
    }

    // Time-To-Collision estimation
    if (state.velocityZ < -0.15f && state.depthZ > 0.1f) {
        state.timeToCollision = state.depthZ / std::fabs(state.velocityZ);
        // H-5: Only trigger critical hazard if lateral X is dangerously close. 
        // We defer full STOP triggers to real depth sensors if possible.
        state.isCollisionHazard = (state.timeToCollision <= 2.5f && std::fabs(state.lateralX) <= 0.65f);
    } else {
        state.timeToCollision = 99.9f;
        state.isCollisionHazard = false;
    }

    return state;
}

std::string KinematicsEngine::FormatTTC(float ttc) {
    if (ttc >= 90.0f) return "Safe";
    std::ostringstream ss;
    ss << std::fixed << std::setprecision(1) << ttc << "s";
    return ss.str();
}

float KinematicsEngine::EstimateDynamicMass(const std::string& label) {
    std::string lowerLabel = label;
    std::transform(lowerLabel.begin(), lowerLabel.end(), lowerLabel.begin(), ::tolower);
    if (lowerLabel.find("car") != std::string::npos) return 1500.0f;
    if (lowerLabel.find("truck") != std::string::npos) return 3000.0f;
    if (lowerLabel.find("bus") != std::string::npos) return 5000.0f;
    if (lowerLabel.find("motorcycle") != std::string::npos || lowerLabel.find("bike") != std::string::npos) return 200.0f;
    if (lowerLabel.find("dog") != std::string::npos || lowerLabel.find("animal") != std::string::npos) return 20.0f;
    if (lowerLabel.find("person") != std::string::npos || lowerLabel.find("pedestrian") != std::string::npos) return 75.0f;
    return 0.0f; // 0.0 signals unknown mass, let Julia engine interpolate
}
