// BlindAssistant_Headless.cpp - Headless Linux Entrypoint for Raspberry Pi/Jetson
#include <iostream>
#include <thread>
#include <chrono>
#include <vector>
#include <string>
#include <cstring>
#include <sstream>
#include <arpa/inet.h>
#include <sys/socket.h>
#include <unistd.h>
#include <opencv2/opencv.hpp>

#include "SafetyConstants.h"
#include "VoiceGuidance.h"
#include "KinematicsEngine.h"
#include "KalmanTracker.h"
#include "OccupancyGrid.h"
#include "HybridVisionEngine.h"

static VoiceGuidance g_voice;
static KinematicsEngine g_kinematics(Safety::DEFAULT_FOCAL_LENGTH_PX, Safety::DEFAULT_FRAME_WIDTH);
static KalmanTracker g_tracker(6, 0.22f);
static OccupancyGrid g_grid(0.45f);
static HybridVisionEngine g_vision;

int main() {
    std::cout << "[INIT] BlindAssistant Headless Edge Node Started." << std::endl;
    g_voice.Initialize();
    g_voice.SpeakAlert(L"System Boot Sequence Initiated.", AlertPriority::ROUTINE);

    // Platform-Aware Camera Backend: Use V4L2 for Linux
    cv::VideoCapture capture(0, cv::CAP_V4L2);
    if (!capture.isOpened()) {
        std::cerr << "[CRITICAL ERROR] Failed to open V4L2 camera on /dev/video0" << std::endl;
        return -1;
    }
    capture.set(cv::CAP_PROP_FRAME_WIDTH, 640);
    capture.set(cv::CAP_PROP_FRAME_HEIGHT, 480);
    capture.set(cv::CAP_PROP_FPS, 30);

    // Setup POSIX UDP Socket for Telemetry
    int udpSocket = socket(AF_INET, SOCK_DGRAM, 0);
    sockaddr_in pythonAddr;
    memset(&pythonAddr, 0, sizeof(pythonAddr));
    pythonAddr.sin_family = AF_INET;
    pythonAddr.sin_port = htons(5558);
    inet_pton(AF_INET, "127.0.0.1", &pythonAddr.sin_addr);

    auto lastTelemetryTick = std::chrono::steady_clock::now();
    cv::Mat frame;

    while (true) {
        capture >> frame;
        if (frame.empty()) {
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
            continue;
        }

        auto rawDetections = g_vision.DetectFrame(frame, true);

        std::vector<cv::Rect> bboxes;
        std::vector<std::string> labels;
        std::vector<float> confs;
        for (const auto& d : rawDetections) {
            bboxes.push_back(d.bbox);
            labels.push_back(d.label);
            confs.push_back(d.confidence);
        }

        auto activeTracks = g_tracker.UpdateTracks(bboxes, labels, confs, 0.033f, g_kinematics);
        auto currentStatus = g_grid.EvaluateCorridors(activeTracks);

        // Telemetry Dispatch (5Hz to save power)
        auto now = std::chrono::steady_clock::now();
        if (std::chrono::duration_cast<std::chrono::milliseconds>(now - lastTelemetryTick).count() > 200) {
            lastTelemetryTick = now;
            // BUG-42 fix: this payload was a hardcoded literal with empty "labels" and
            // "pedestrians" arrays regardless of what activeTracks actually held. Every other
            // producer on this wire — BlindAssistant_VC.cpp's Windows build — serialises the real
            // tracked labels and, for the person class, real (x, y) pedestrian coordinates in
            // metres so Julia's social-force crowd navigation has something to act on. The headless
            // build is the one that runs on the Raspberry Pi/Jetson target this hardware plan is
            // for, so on that exact hardware, crowd navigation (FR-8) was silently and permanently
            // fed nothing. Mirrors BlindAssistant_VC.cpp's ProcessNextNavigationFrame construction.
            std::ostringstream jsonPayload;
            jsonPayload << "{ \"type\": \"scene\", \"labels\": [";
            for (size_t i = 0; i < activeTracks.size(); ++i) {
                jsonPayload << "\"" << activeTracks[i].label << "\"";
                if (i < activeTracks.size() - 1) jsonPayload << ", ";
            }
            jsonPayload << "], \"pedestrians\": [";
            bool firstPed = true;
            for (size_t i = 0; i < activeTracks.size(); ++i) {
                if (activeTracks[i].label == "Person Ahead" || activeTracks[i].label == "person") {
                    if (!firstPed) jsonPayload << ", ";
                    float px = ((activeTracks[i].GetCenter().x / 640.0f) - 0.5f) * 5.0f;
                    float py = activeTracks[i].kinematics.depthZ;
                    jsonPayload << "{ \"x\": " << px << ", \"y\": " << py << " }";
                    firstPed = false;
                }
            }
            jsonPayload << "] }";
            std::string payloadStr = jsonPayload.str();
            sendto(udpSocket, payloadStr.c_str(), payloadStr.length(), 0, (sockaddr*)&pythonAddr, sizeof(pythonAddr));
        }

        // Warning Logic
        float minDepth = 99.0f;
        float targetAzimuth = 0.0f;
        for (const auto& obs : activeTracks) {
            if (obs.kinematics.depthZ < minDepth) {
                minDepth = obs.kinematics.depthZ;
                targetAzimuth = ((obs.GetCenter().x / 640.0f) * 180.0f) - 90.0f;
            }
        }
        if (minDepth < 1.7f) {
            g_voice.PlaySonarWarning(minDepth, targetAzimuth);
        }

        AlertPriority prio = AlertPriority::ROUTINE;
        if (currentStatus.threatLevel == 4 || currentStatus.recommendedCommand == NavigationCommand::STOP_IMMEDIATE) {
            prio = AlertPriority::CRITICAL_EMERGENCY;
        } else if (currentStatus.threatLevel >= 3 || currentStatus.recommendedCommand != NavigationCommand::CLEAR_CORRIDOR) {
            prio = AlertPriority::WARNING;
        }
        g_voice.SpeakAlert(currentStatus.voicePrompt, prio);

        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }

    close(udpSocket);
    return 0;
}
