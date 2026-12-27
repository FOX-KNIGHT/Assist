// BlindAssistant_Headless.cpp - Headless POSIX Entrypoint (macOS ARM64 / Linux / RPi / Jetson)
#include <algorithm>
#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <sstream>
#include <string>
#include <thread>
#include <vector>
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
#include "VerifyPipeline.h"

static VoiceGuidance g_voice;
static KinematicsEngine g_kinematics(Safety::DEFAULT_FOCAL_LENGTH_PX, Safety::DEFAULT_FRAME_WIDTH);
static KalmanTracker g_tracker(Safety::MAX_MISSED_FRAMES, Safety::IOU_THRESHOLD);
static OccupancyGrid g_grid(0.45f);
static HybridVisionEngine g_vision;
static std::atomic<bool> g_running{true};

static void HandleSignal(int) {
    g_running.store(false);
}

static std::string EscapeJson(const std::string& input) {
    std::string out;
    out.reserve(input.size());
    for (char c : input) {
        if (c == '"' || c == '\\') out.push_back('\\');
        out.push_back(c);
    }
    return out;
}

int main(int argc, char** argv) {
    for (int i = 1; i < argc; ++i) {
        if (std::string(argv[i]) == "--verify") {
            auto report = VerifyPipeline::RunComprehensiveQA();
            std::cout << report.summaryLog << std::endl;
            return report.passedAllChecks ? 0 : 1;
        }
    }

    std::signal(SIGINT, HandleSignal);
    std::signal(SIGTERM, HandleSignal);

    std::cout << "[INIT] BlindAssistant Headless Edge Node Started." << std::endl;
    {
        float fx = 0.0f, fy = 0.0f, cx = 0.0f;
        bool hasReal = false;
        if (g_vision.GetIntrinsics(fx, fy, cx, hasReal)) {
            g_kinematics.SetIntrinsics(fx, fy, cx, Safety::DEFAULT_FRAME_WIDTH);
        }
    }
    g_voice.Initialize();
    g_voice.SpeakAlert(L"System Boot Sequence Initiated.", AlertPriority::ROUTINE);

#ifdef __APPLE__
    cv::VideoCapture capture(0, cv::CAP_AVFOUNDATION);
#else
    cv::VideoCapture capture(0, cv::CAP_V4L2);
#endif
    if (!capture.isOpened()) {
        capture.open(0);
    }
    if (!capture.isOpened()) {
        std::cerr << "[CRITICAL ERROR] Failed to open default camera device" << std::endl;
        return -1;
    }
    capture.set(cv::CAP_PROP_FRAME_WIDTH, (int)Safety::DEFAULT_FRAME_WIDTH);
    capture.set(cv::CAP_PROP_FRAME_HEIGHT, (int)Safety::DEFAULT_FRAME_HEIGHT);
    capture.set(cv::CAP_PROP_FPS, 30);

    // Command listener on UDP :5557 (mirrors Windows BlindAssistant_VC.cpp)
    std::thread cmdThread([]() {
        const char* envSecret = std::getenv("IPC_SECRET");
        if (!envSecret || std::string(envSecret) == "default_secret" || std::strlen(envSecret) == 0) {
            std::cerr << "[CRITICAL ERROR] IPC_SECRET missing or insecure. UDP :5557 command listener disabled." << std::endl;
            return;
        }
        const std::string expectedAuth = std::string("AUTH ") + envSecret + "|";

        int recvSocket = socket(AF_INET, SOCK_DGRAM, 0);
        if (recvSocket < 0) return;

        timeval tv{ 0, 250000 };
        setsockopt(recvSocket, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));

        sockaddr_in localAddr{};
        localAddr.sin_family = AF_INET;
        localAddr.sin_port = htons(5557);
        inet_pton(AF_INET, "127.0.0.1", &localAddr.sin_addr);

        if (bind(recvSocket, (sockaddr*)&localAddr, sizeof(localAddr)) != 0) {
            std::cerr << "[CRITICAL ERROR] Failed to bind UDP :5557 command listener." << std::endl;
            close(recvSocket);
            return;
        }

        auto lastCmdTick = std::chrono::steady_clock::now() - std::chrono::seconds(1);
        char buffer[512];
        while (g_running.load()) {
            ssize_t bytesIn = recv(recvSocket, buffer, sizeof(buffer) - 1, 0);
            if (bytesIn <= 0) continue;
            buffer[bytesIn] = '\0';
            std::string payload(buffer);
            while (!payload.empty() && (payload.back() == '\n' || payload.back() == '\r')) {
                payload.pop_back();
            }
            if (payload.find(expectedAuth) != 0) continue;

            std::string cmd = payload.substr(expectedAuth.length());
            const bool isCritical = (cmd == "SOS_ALERT" || cmd == "EMERGENCY_DETECTED" || cmd == "PRIVACY_ON");
            auto nowCmd = std::chrono::steady_clock::now();
            if (!isCritical && std::chrono::duration_cast<std::chrono::milliseconds>(nowCmd - lastCmdTick).count() < 500) continue;
            lastCmdTick = nowCmd;

            std::wstring wcmd;
            AlertPriority prio = AlertPriority::WARNING;
            if (cmd == "PRIVACY_ON") {
                g_vision.SetPrivacyMode(true);
                wcmd = L"Privacy Mode Activated. Cloud APIs disabled and Edge Blurring engaged.";
                prio = AlertPriority::CRITICAL_EMERGENCY;
            } else if (cmd == "PRIVACY_OFF") {
                g_vision.SetPrivacyMode(false);
                wcmd = L"Privacy Mode Deactivated.";
                prio = AlertPriority::ROUTINE;
            } else if (cmd == "SOS_ALERT") {
                wcmd = L"Emergency. Distress detected. Contacting your emergency contact now. Stop walking and stay where you are.";
                prio = AlertPriority::CRITICAL_EMERGENCY;
            } else if (cmd == "EMERGENCY_DETECTED") {
                wcmd = L"Medical emergency detected. Help is being contacted. Stay still.";
                prio = AlertPriority::CRITICAL_EMERGENCY;
            } else if (cmd == "WHISPER_DETECTED") {
                wcmd = L"Someone is speaking quietly close behind you. Stay alert.";
                prio = AlertPriority::WARNING;
            } else if (cmd == "PROXIMITY_WARNING") {
                wcmd = L"A person is following unusually close to you.";
                prio = AlertPriority::WARNING;
            } else if (cmd.rfind("SAY:", 0) == 0) {
                std::string text = cmd.substr(4);
                wcmd.assign(text.begin(), text.end());
                prio = AlertPriority::WARNING;
            } else {
                std::cerr << "[UDP CMD] Ignoring unrecognised command: " << cmd << std::endl;
            }
            if (!wcmd.empty()) {
                g_voice.SpeakAlert(wcmd, prio);
            }
        }
        close(recvSocket);
    });

    // Setup POSIX UDP Socket for Telemetry (:5558)
    int udpSocket = socket(AF_INET, SOCK_DGRAM, 0);
    sockaddr_in pythonAddr{};
    pythonAddr.sin_family = AF_INET;
    pythonAddr.sin_port = htons(5558);
    inet_pton(AF_INET, "127.0.0.1", &pythonAddr.sin_addr);

    auto lastTelemetryTick = std::chrono::steady_clock::now();
    auto lastFrameTick = std::chrono::steady_clock::now();
    cv::Mat frame;

    while (g_running.load()) {
        capture >> frame;
        if (frame.empty()) {
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
            continue;
        }

        auto frameNow = std::chrono::steady_clock::now();
        float dtSeconds = std::chrono::duration<float>(frameNow - lastFrameTick).count();
        lastFrameTick = frameNow;
        dtSeconds = (std::max)(0.005f, (std::min)(0.25f, dtSeconds));
        const float frameW = (float)(std::max)(1, frame.cols);

        auto rawDetections = g_vision.DetectFrame(frame, true);

        std::vector<cv::Rect> bboxes;
        std::vector<std::string> labels;
        std::vector<float> confs;
        for (const auto& d : rawDetections) {
            bboxes.push_back(d.bbox);
            labels.push_back(d.label);
            confs.push_back(d.confidence);
        }

        g_kinematics.SetFrameWidth(frameW);
        auto activeTracks = g_tracker.UpdateTracks(bboxes, labels, confs, dtSeconds, g_kinematics);
        auto currentStatus = g_grid.EvaluateCorridors(
            activeTracks,
            frameW,
            g_kinematics.GetFocalLengthX(),
            g_kinematics.GetPrincipalX()
        );

        if (std::chrono::duration_cast<std::chrono::milliseconds>(frameNow - lastTelemetryTick).count() > 200) {
            lastTelemetryTick = frameNow;
            std::ostringstream jsonPayload;
            jsonPayload << "{ \"type\": \"scene\", \"labels\": [";
            for (size_t i = 0; i < activeTracks.size(); ++i) {
                jsonPayload << "\"" << EscapeJson(activeTracks[i].label) << "\"";
                if (i < activeTracks.size() - 1) jsonPayload << ", ";
            }
            jsonPayload << "], \"pedestrians\": [";
            bool firstPed = true;
            for (size_t i = 0; i < activeTracks.size(); ++i) {
                if (activeTracks[i].label == "Person Ahead" || activeTracks[i].label == "person") {
                    if (!firstPed) jsonPayload << ", ";
                    float px = activeTracks[i].kinematics.lateralX;
                    float py = activeTracks[i].kinematics.depthZ;
                    jsonPayload << "{ \"x\": " << px << ", \"y\": " << py << " }";
                    firstPed = false;
                }
            }
            jsonPayload << "] }";
            std::string payloadStr = jsonPayload.str();
            if (udpSocket >= 0) {
                sendto(udpSocket, payloadStr.c_str(), payloadStr.length(), 0, (sockaddr*)&pythonAddr, sizeof(pythonAddr));
            }
        }

        float minDepth = 99.0f;
        float targetAzimuth = 0.0f;
        for (const auto& obs : activeTracks) {
            if (obs.kinematics.depthZ < minDepth) {
                minDepth = obs.kinematics.depthZ;
                targetAzimuth = ((obs.GetCenter().x / frameW) * 180.0f) - 90.0f;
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

    if (udpSocket >= 0) close(udpSocket);
    if (cmdThread.joinable()) cmdThread.join();
    return 0;
}
