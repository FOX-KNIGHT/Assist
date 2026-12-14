// OccupancyGrid.cpp - Egocentric Spatial Occupancy Grid Implementation
// BlindAssistant VC++ - Assistive Vision & Navigation Platform

#include "OccupancyGrid.h"
#include "SafetyConstants.h"
#include <algorithm>
#include <cmath>
#include <cwctype>
#include <sstream>
#include <iomanip>

OccupancyGrid::OccupancyGrid(float corridorHalfWidth)
    : m_corridorHalfWidth(corridorHalfWidth) {
}

CorridorZoneStatus OccupancyGrid::EvaluateCorridors(const std::vector<TrackedObstacle>& obstacles,
                                                      float frameWidth,
                                                      float focalLengthPx,
                                                      float principalX) {
    CorridorZoneStatus status = { 0 };
    status.leftOccupied = false;
    status.centerOccupied = false;
    status.rightOccupied = false;
    status.closestCenterDepthMeters = 99.0f;
    status.recommendedSteps = 1;
    status.approachingSpeedMps = 0.0f;
    status.threatLevel = 1; // 1 = Clear routine

    const float fx = (focalLengthPx > 0.0f) ? focalLengthPx : Safety::DEFAULT_FOCAL_LENGTH_PX;
    const float w = (frameWidth > 0.0f) ? frameWidth : Safety::DEFAULT_FRAME_WIDTH;
    const float cx = (principalX > 0.0f) ? principalX : (w * 0.5f);
    const float centerHalfBand = m_corridorHalfWidth + 0.13f; // default ~0.58m

    float maxRightEdgeLatX = 0.0f;
    float minLeftEdgeLatX = 0.0f;
    float closestCenterLatX = 0.0f;
    float leftMinDepth = 99.0f;
    float rightMinDepth = 99.0f;
    std::string closestLabel = "Obstacle";

    for (const auto& obs : obstacles) {
        float depthZ = obs.kinematics.depthZ;
        if (depthZ > 4.5f && !(obs.kinematics.isCollisionHazard && obs.kinematics.timeToCollision <= 3.0f)) continue;

        float leftEdgePx = (float)obs.bbox.x - cx;
        float rightEdgePx = (float)(obs.bbox.x + obs.bbox.width) - cx;
        float leftEdgeLatX = (leftEdgePx * depthZ) / fx;
        float rightEdgeLatX = (rightEdgePx * depthZ) / fx;
        float objCenterLatX = 0.5f * (leftEdgeLatX + rightEdgeLatX);

        float approachSpeed = -obs.kinematics.velocityZ;

        // Mutually consistent spatial zones: center [-band, +band], left [-2.0, -band), right (+band, +2.0]
        if (rightEdgeLatX >= -centerHalfBand && leftEdgeLatX <= centerHalfBand) {
            status.centerOccupied = true;
            if (depthZ < status.closestCenterDepthMeters) {
                status.closestCenterDepthMeters = depthZ;
                status.approachingSpeedMps = (std::max)(0.0f, approachSpeed);
                maxRightEdgeLatX = rightEdgeLatX;
                minLeftEdgeLatX = leftEdgeLatX;
                closestCenterLatX = objCenterLatX;
                closestLabel = obs.label;
            }
        }
        if (leftEdgeLatX < -centerHalfBand && rightEdgeLatX >= -2.0f) {
            status.leftOccupied = true;
            leftMinDepth = (std::min)(leftMinDepth, depthZ);
        }
        if (rightEdgeLatX > centerHalfBand && leftEdgeLatX <= 2.0f) {
            status.rightOccupied = true;
            rightMinDepth = (std::min)(rightMinDepth, depthZ);
        }
    }

    if (status.centerOccupied) {
        if (status.closestCenterDepthMeters <= 1.4f || status.approachingSpeedMps >= 0.9f) {
            status.threatLevel = 4;
        } else if (status.approachingSpeedMps >= 0.25f) {
            status.threatLevel = 3;
        } else {
            status.threatLevel = 2;
        }
    }

    if (status.centerOccupied) {
        if (status.closestCenterDepthMeters <= 1.4f || (status.leftOccupied && status.rightOccupied)) {
            status.recommendedCommand = NavigationCommand::STOP_IMMEDIATE;
            status.recommendedSteps = 0;
        } else if (!status.rightOccupied && !status.leftOccupied) {
            // Both sides clear: sidestep opposite the obstacle's bias (or wider side clearance)
            bool goLeft = (closestCenterLatX > 0.05f) ||
                          (std::fabs(closestCenterLatX) <= 0.05f && leftMinDepth > rightMinDepth);
            if (goLeft) {
                status.recommendedCommand = NavigationCommand::MOVE_LEFT;
                float clearanceNeeded = (std::max)(0.45f, std::fabs(minLeftEdgeLatX) + 0.40f);
                status.recommendedSteps = (std::max)(1, (std::min)(3, (int)std::ceil(clearanceNeeded / 0.45f)));
            } else {
                status.recommendedCommand = NavigationCommand::MOVE_RIGHT;
                float clearanceNeeded = (std::max)(0.45f, maxRightEdgeLatX + 0.40f);
                status.recommendedSteps = (std::max)(1, (std::min)(3, (int)std::ceil(clearanceNeeded / 0.45f)));
            }
        } else if (!status.rightOccupied) {
            status.recommendedCommand = NavigationCommand::MOVE_RIGHT;
            float clearanceNeeded = (std::max)(0.45f, maxRightEdgeLatX + 0.40f);
            status.recommendedSteps = (std::max)(1, (std::min)(3, (int)std::ceil(clearanceNeeded / 0.45f)));
        } else {
            status.recommendedCommand = NavigationCommand::MOVE_LEFT;
            float clearanceNeeded = (std::max)(0.45f, std::fabs(minLeftEdgeLatX) + 0.40f);
            status.recommendedSteps = (std::max)(1, (std::min)(3, (int)std::ceil(clearanceNeeded / 0.45f)));
        }
    } else {
        if (status.leftOccupied || status.rightOccupied) {
            status.recommendedCommand = NavigationCommand::CAUTION_SLOW;
        } else {
            status.recommendedCommand = NavigationCommand::CLEAR_CORRIDOR;
        }
    }

    status.voicePrompt = CommandToVoiceString(
        status.recommendedCommand,
        status.closestCenterDepthMeters,
        status.recommendedSteps,
        status.approachingSpeedMps,
        status.threatLevel,
        closestLabel
    );
    return status;
}

static std::wstring FormatRoundedMeters(float meters) {
    if (meters <= 1.0f) return L"one meter";
    int rounded = (std::max)(1, (int)std::lround(meters));
    return std::to_wstring(rounded) + L" meters";
}

std::wstring OccupancyGrid::CommandToVoiceString(NavigationCommand cmd, float closestDepth, int steps,
                                                 float approachSpeed, int threatLevel,
                                                 const std::string& closestLabel) {
    std::wstring subject(closestLabel.begin(), closestLabel.end());
    if (subject.empty() || subject == L"Person Ahead" || subject == L"Approaching Pedestrian") {
        subject = L"Person";
    } else {
        subject[0] = (wchar_t)std::towupper(subject[0]);
    }
    const std::wstring distStr = FormatRoundedMeters(closestDepth);

    std::wstringstream ss;
    switch (cmd) {
    case NavigationCommand::STOP_IMMEDIATE:
        if (threatLevel == 4 && approachSpeed > 0.4f) {
            ss << L"EMERGENCY STOP! " << subject << L" fast approaching!";
        } else {
            ss << L"STOP! Immediate " << subject << L" at " << distStr << L"!";
        }
        break;
    case NavigationCommand::MOVE_RIGHT:
        ss << L"Take " << steps << L" step" << (steps > 1 ? L"s" : L"") << L" Right. ";
        if (threatLevel >= 3 && approachSpeed > 0.2f) {
            ss << subject << L" approaching.";
        } else {
            ss << subject << L" " << distStr << L" ahead.";
        }
        break;
    case NavigationCommand::MOVE_LEFT:
        ss << L"Take " << steps << L" step" << (steps > 1 ? L"s" : L"") << L" Left. ";
        if (threatLevel >= 3 && approachSpeed > 0.2f) {
            ss << subject << L" approaching.";
        } else {
            ss << subject << L" " << distStr << L" ahead.";
        }
        break;
    case NavigationCommand::CAUTION_SLOW:
        ss << L"Caution side obstacle. Walkway clear.";
        break;
    case NavigationCommand::CLEAR_CORRIDOR:
    default:
        ss << L"Corridor clear ahead.";
        break;
    }
    return ss.str();
}
