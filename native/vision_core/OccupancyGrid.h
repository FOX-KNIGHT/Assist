// OccupancyGrid.h - Egocentric Spatial Occupancy Grid & Safe Path Guidance
// BlindAssistant VC++ - Assistive Vision & Navigation Platform

#pragma once
#include <vector>
#include <string>
#include "KalmanTracker.h"
#include "SafetyConstants.h"

enum class NavigationCommand {
    CLEAR_CORRIDOR = 0,
    MOVE_LEFT = 1,
    MOVE_RIGHT = 2,
    STOP_IMMEDIATE = 3,
    CAUTION_SLOW = 4
};

struct CorridorZoneStatus {
    bool leftOccupied;
    bool centerOccupied;
    bool rightOccupied;
    float closestCenterDepthMeters;
    int recommendedSteps;       // Number of physical human steps (0.45m/step) needed to clear hazard
    float approachingSpeedMps;  // Speed of person approaching towards camera (m/s)
    int threatLevel;            // Threat severity: 1 (Clear), 2 (Static), 3 (Approaching), 4 (Critical Fast Approach)
    NavigationCommand recommendedCommand;
    std::wstring voicePrompt;
};

class OccupancyGrid {
public:
    OccupancyGrid(float corridorHalfWidth = 0.45f);

    CorridorZoneStatus EvaluateCorridors(const std::vector<TrackedObstacle>& obstacles,
                                         float frameWidth = Safety::DEFAULT_FRAME_WIDTH,
                                         float focalLengthPx = Safety::DEFAULT_FOCAL_LENGTH_PX,
                                         float principalX = -1.0f);

    static std::wstring CommandToVoiceString(NavigationCommand cmd, float closestDepth, int steps = 1,
                                             float approachSpeed = 0.0f, int threatLevel = 1,
                                             const std::string& closestLabel = "Obstacle");

private:
    float m_corridorHalfWidth;
};
