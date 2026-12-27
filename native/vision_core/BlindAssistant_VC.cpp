// BlindAssistant_VC.cpp - Single Unified Assistive Vision & Navigation Platform
// DRDO Computer Vision Project Pipeline - Real Industry Product Mode

#include <winsock2.h>
#include <ws2tcpip.h>
#pragma comment(lib, "ws2_32.lib")
#include <windows.h>
#include <commctrl.h>
#include <opencv2/opencv.hpp>
#include <string>
#include <vector>
#include <sstream>
#include <atomic>
#include <iomanip>
#include <thread>

#include "VoiceGuidance.h"
#include "KinematicsEngine.h"
#include "KalmanTracker.h"
#include "OccupancyGrid.h"
#include "HybridVisionEngine.h"
#include "VerifyPipeline.h"

#pragma comment(lib, "comctl32.lib")

#define IDC_BTN_CAMERA_TOGGLE 801
#define IDC_BTN_CAMERA_SWITCH 802
#define IDC_BTN_MUTE          803
#define IDC_BTN_SPEECH_RATE   804
#define IDC_BTN_VERIFY        805
#define ID_TIMER_FRAME        901

static VoiceGuidance g_voice;
#include "SafetyConstants.h"
static KinematicsEngine g_kinematics(Safety::DEFAULT_FOCAL_LENGTH_PX, Safety::DEFAULT_FRAME_WIDTH);
static KalmanTracker g_tracker(Safety::MAX_MISSED_FRAMES, Safety::IOU_THRESHOLD);
static OccupancyGrid g_grid(0.45f);
static HybridVisionEngine g_vision;

static int g_cameraIndex = 0;
static bool g_cameraActive = true;
static cv::VideoCapture* g_pCapture = nullptr;
static cv::Mat g_currentFrame;
static std::vector<TrackedObstacle> g_activeTracks;
static CorridorZoneStatus g_currentStatus;
static std::wstring g_lastSpokenPrompt = L"";
static bool g_fastSpeechRate = false;
static SOCKET g_udpSocket = INVALID_SOCKET;
static sockaddr_in g_pythonAddr;
static ULONGLONG g_lastTelemetryTick = 0;
static std::atomic<bool> g_cmdRunning{false};
static std::thread g_cmdThread;
static SOCKET g_cmdSocket = INVALID_SOCKET;

void InitTelemetrySocket() {
    float fx = 0.0f, fy = 0.0f, cx = 0.0f;
    bool hasReal = false;
    if (g_vision.GetIntrinsics(fx, fy, cx, hasReal)) {
        g_kinematics.SetIntrinsics(fx, fy, cx, Safety::DEFAULT_FRAME_WIDTH);
    }

    WSADATA wsaData;
    if (WSAStartup(MAKEWORD(2, 2), &wsaData) == 0) {
        g_udpSocket = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
        g_pythonAddr.sin_family = AF_INET;
        g_pythonAddr.sin_port = htons(5558);
        inet_pton(AF_INET, "127.0.0.1", &g_pythonAddr.sin_addr);

        g_cmdRunning.store(true);
        g_cmdThread = std::thread([]() {
            SOCKET recvSocket = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
            if (recvSocket == INVALID_SOCKET) return;
            DWORD timeoutMs = 250;
            setsockopt(recvSocket, SOL_SOCKET, SO_RCVTIMEO, (const char*)&timeoutMs, sizeof(timeoutMs));
            g_cmdSocket = recvSocket;

            sockaddr_in localAddr{};
            localAddr.sin_family = AF_INET;
            localAddr.sin_port = htons(5557);
            inet_pton(AF_INET, "127.0.0.1", &localAddr.sin_addr);

            if (bind(recvSocket, (sockaddr*)&localAddr, sizeof(localAddr)) != 0) {
                std::cerr << "[CRITICAL ERROR] Failed to bind C++ UDP command listener. Port may be in use." << std::endl;
                closesocket(recvSocket);
                g_cmdSocket = INVALID_SOCKET;
                return;
            }

            char* envSecret = nullptr;
            size_t len = 0;
            std::string expectedAuth;
            if (_dupenv_s(&envSecret, &len, "IPC_SECRET") == 0 && envSecret != nullptr && std::string(envSecret) != "default_secret" && envSecret[0] != '\0') {
                expectedAuth = "AUTH " + std::string(envSecret) + "|";
                free(envSecret);
            } else {
                std::cerr << "[CRITICAL ERROR] IPC_SECRET missing or insecure. C++ UDP command listener disabled for safety." << std::endl;
                if (envSecret != nullptr) free(envSecret);
                closesocket(recvSocket);
                g_cmdSocket = INVALID_SOCKET;
                return;
            }

            ULONGLONG lastCmdTick = 0;
            char buffer[512];
            while (g_cmdRunning.load()) {
                int bytesIn = recv(recvSocket, buffer, 511, 0);
                if (bytesIn > 0) {
                    buffer[bytesIn] = '\0';
                    std::string payload(buffer);
                    while (!payload.empty() && (payload.back() == '\n' || payload.back() == '\r')) {
                        payload.pop_back();
                    }
                    if (payload.find(expectedAuth) == 0) {
                        std::string cmd = payload.substr(expectedAuth.length());
                        const bool isCritical = (cmd == "SOS_ALERT" || cmd == "EMERGENCY_DETECTED" || cmd == "PRIVACY_ON");
                        ULONGLONG now = GetTickCount64();
                        if (!isCritical && (now - lastCmdTick < 500)) continue;
                        lastCmdTick = now;

                        std::wstring wcmd;
                        AlertPriority prio = AlertPriority::WARNING;
                        bool speak = true;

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
                            speak = false;
                        }

                        if (speak && !wcmd.empty()) {
                            g_voice.SpeakAlert(wcmd, prio);
                        }
                    }
                }
            }
            closesocket(recvSocket);
            g_cmdSocket = INVALID_SOCKET;
        });
    }
}

void ShutdownTelemetrySocket() {
    g_cmdRunning.store(false);
    if (g_cmdSocket != INVALID_SOCKET) {
        closesocket(g_cmdSocket);
        g_cmdSocket = INVALID_SOCKET;
    }
    if (g_cmdThread.joinable()) {
        g_cmdThread.join();
    }
    if (g_udpSocket != INVALID_SOCKET) {
        closesocket(g_udpSocket);
        g_udpSocket = INVALID_SOCKET;
    }
    WSACleanup();
}

void EnsureCameraOpen(HWND hwnd) {
    if (!g_pCapture) {
        // Industry standard on Windows: use DirectShow backend (CAP_DSHOW) for zero-latency camera opening
        g_pCapture = new cv::VideoCapture(g_cameraIndex, cv::CAP_DSHOW);
        if (g_pCapture->isOpened()) {
            g_pCapture->set(cv::CAP_PROP_FRAME_WIDTH, 640);
            g_pCapture->set(cv::CAP_PROP_FRAME_HEIGHT, 480);
            g_cameraActive = true;
        } else {
            g_cameraActive = false;
        }
    }
}

void DrawMatToHDC(HDC hdc, const cv::Mat& mat, const RECT& targetRect) {
    if (mat.empty()) return;
    cv::Mat displayMat = mat;
    if (!displayMat.isContinuous() || ((displayMat.cols * displayMat.elemSize()) % 4) != 0) {
        int alignedW = (displayMat.cols + 3) & ~3;
        cv::Mat padded(displayMat.rows, alignedW, displayMat.type(), cv::Scalar(0, 0, 0));
        displayMat.copyTo(padded(cv::Rect(0, 0, displayMat.cols, displayMat.rows)));
        displayMat = padded;
    }

    BITMAPINFO bmi = { 0 };
    bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    bmi.bmiHeader.biWidth = displayMat.cols;
    bmi.bmiHeader.biHeight = -displayMat.rows;
    bmi.bmiHeader.biPlanes = 1;
    bmi.bmiHeader.biBitCount = 24;
    bmi.bmiHeader.biCompression = BI_RGB;

    int dstW = targetRect.right - targetRect.left;
    int dstH = targetRect.bottom - targetRect.top;

    SetStretchBltMode(hdc, COLORONCOLOR);
    StretchDIBits(hdc, targetRect.left, targetRect.top, dstW, dstH,
        0, 0, displayMat.cols, displayMat.rows, displayMat.data, &bmi, DIB_RGB_COLORS, SRCCOPY);
}

void ProcessNextNavigationFrame(HWND hwnd) {
    static ULONGLONG lastFrameTick = GetTickCount64();
    cv::Mat liveFrame;
    if (g_cameraActive && g_pCapture && g_pCapture->isOpened()) {
        *g_pCapture >> liveFrame;
    }

    if (liveFrame.empty()) {
        // Fallback display if physical camera disconnected (keep out of detector!)
        g_currentFrame = cv::Mat(480, 640, CV_8UC3, cv::Scalar(24, 28, 36));
        cv::putText(g_currentFrame, "SEARCHING FOR PHYSICAL WEBCAM FEED...", cv::Point(140, 240),
                    cv::FONT_HERSHEY_SIMPLEX, 0.6, cv::Scalar(160, 180, 200), 2);
    } else {
        g_currentFrame = liveFrame;
        ULONGLONG frameNow = GetTickCount64();
        float dtSeconds = (float)(frameNow - lastFrameTick) / 1000.0f;
        lastFrameTick = frameNow;
        if (dtSeconds < 0.005f) dtSeconds = 0.005f;
        if (dtSeconds > 0.25f) dtSeconds = 0.25f;

        auto rawDetections = g_vision.DetectFrame(g_currentFrame, true);

        std::vector<cv::Rect> bboxes;
        std::vector<std::string> labels;
        std::vector<float> confs;
        for (const auto& d : rawDetections) {
            bboxes.push_back(d.bbox);
            labels.push_back(d.label);
            confs.push_back(d.confidence);
        }

        g_kinematics.SetFrameWidth((float)g_currentFrame.cols);
        g_activeTracks = g_tracker.UpdateTracks(bboxes, labels, confs, dtSeconds, g_kinematics);
        g_currentStatus = g_grid.EvaluateCorridors(
            g_activeTracks,
            (float)g_currentFrame.cols,
            g_kinematics.GetFocalLengthX(),
            g_kinematics.GetPrincipalX()
        );

        // Overlay Kalman Trajectory HUD onto live frame
        for (const auto& obs : g_activeTracks) {
            cv::rectangle(g_currentFrame, obs.bbox, obs.color, 3);

            // Draw predicted velocity arrow
            cv::Point center = obs.GetCenter();
            cv::Point predCenter(center.x + (int)(obs.kinematics.velocityX * 35.0f),
                                 center.y + (int)(obs.kinematics.velocityZ * -35.0f));
            cv::arrowedLine(g_currentFrame, center, predCenter, cv::Scalar(0, 255, 255), 2);

            std::ostringstream ss;
            ss << "#" << obs.id << " " << obs.label << " | Z:" << std::fixed << std::setprecision(1) << obs.kinematics.depthZ << "m";
            if (obs.kinematics.isCollisionHazard) {
                ss << " [TTC:" << KinematicsEngine::FormatTTC(obs.kinematics.timeToCollision) << "]";
            }

            std::string infoStr = ss.str();
            int baseLine = 0;
            cv::Size size = cv::getTextSize(infoStr, cv::FONT_HERSHEY_SIMPLEX, 0.55, 2, &baseLine);
            cv::rectangle(g_currentFrame, cv::Point(obs.bbox.x, (std::max)(0, obs.bbox.y - size.height - 10)),
                          cv::Point(obs.bbox.x + size.width + 6, obs.bbox.y), obs.color, -1);
            cv::putText(g_currentFrame, infoStr, cv::Point(obs.bbox.x + 3, obs.bbox.y - 5),
                        cv::FONT_HERSHEY_SIMPLEX, 0.55, cv::Scalar(0, 0, 0), 2);
        }

        const float frameW = (float)(std::max)(1, g_currentFrame.cols);
        ULONGLONG now = GetTickCount64();
        if (g_udpSocket != INVALID_SOCKET && (now - g_lastTelemetryTick > 200)) {
            g_lastTelemetryTick = now;
            std::ostringstream jsonPayload;
            jsonPayload << "{ \"type\": \"scene\", \"labels\": [";
            for (size_t i = 0; i < g_activeTracks.size(); ++i) {
                std::string esc;
                for (char ch : g_activeTracks[i].label) {
                    if (ch == '"' || ch == '\\') esc.push_back('\\');
                    esc.push_back(ch);
                }
                jsonPayload << "\"" << esc << "\"";
                if (i < g_activeTracks.size() - 1) jsonPayload << ", ";
            }
            jsonPayload << "], \"pedestrians\": [";
            bool firstPed = true;
            for (size_t i = 0; i < g_activeTracks.size(); ++i) {
                if (g_activeTracks[i].label == "Person Ahead" || g_activeTracks[i].label == "person") {
                    if (!firstPed) jsonPayload << ", ";
                    float x = g_activeTracks[i].kinematics.lateralX;
                    float y = g_activeTracks[i].kinematics.depthZ;
                    jsonPayload << "{ \"x\": " << x << ", \"y\": " << y << " }";
                    firstPed = false;
                }
            }
            jsonPayload << "] }";
            std::string payloadStr = jsonPayload.str();
            sendto(g_udpSocket, payloadStr.c_str(), (int)payloadStr.length(), 0, (sockaddr*)&g_pythonAddr, sizeof(g_pythonAddr));
        }

        // Trigger Acoustic Sonar Warning & Spatial SAPI Voice Alert
        float minDepth = 99.0f;
        float targetAzimuth = 0.0f;
        for (const auto& obs : g_activeTracks) {
            if (obs.kinematics.depthZ < minDepth) {
                minDepth = obs.kinematics.depthZ;
                targetAzimuth = ((obs.GetCenter().x / frameW) * 180.0f) - 90.0f;
            }
        }
        if (minDepth < 1.7f) {
            g_voice.PlaySonarWarning(minDepth, targetAzimuth);
        }

        AlertPriority prio = AlertPriority::ROUTINE;
        if (g_currentStatus.threatLevel == 4 || g_currentStatus.recommendedCommand == NavigationCommand::STOP_IMMEDIATE) {
            prio = AlertPriority::CRITICAL_EMERGENCY;
        } else if (g_currentStatus.threatLevel >= 3 || g_currentStatus.recommendedCommand != NavigationCommand::CLEAR_CORRIDOR) {
            prio = AlertPriority::WARNING;
        }
        g_voice.SpeakAlert(g_currentStatus.voicePrompt, prio);
        g_lastSpokenPrompt = g_currentStatus.voicePrompt;
    }

    InvalidateRect(hwnd, NULL, FALSE);
}

void DrawCyberCockpitHUD(HDC hdc, const RECT& r) {
    SetBkMode(hdc, TRANSPARENT);

    // 1. Sleek Top Header Navigation Banner
    RECT headerBox = { 25, 15, r.right - 25, 50 };
    HBRUSH headerBrush = CreateSolidBrush(RGB(18, 24, 34));
    FillRect(hdc, &headerBox, headerBrush);
    DeleteObject(headerBrush);

    HPEN accentPen = CreatePen(PS_SOLID, 2, RGB(0, 180, 240));
    HPEN oldPen = (HPEN)SelectObject(hdc, accentPen);
    MoveToEx(hdc, headerBox.left, headerBox.bottom, NULL);
    LineTo(hdc, headerBox.right, headerBox.bottom);

    SetTextColor(hdc, RGB(0, 220, 255));
    const wchar_t* hdr = L"[LIVE 30 FPS]  DRDO BLIND-ASSISTANT VC++  |  REAL-TIME SPATIAL VISION & ACOUSTIC NAVIGATION COCKPIT";
    TextOutW(hdc, headerBox.left + 15, headerBox.top + 9, hdr, (int)wcslen(hdr));

    // 2. High-Tech Video Frame Border around Camera Feed
    RECT videoFrame = { 23, 63, 667, 547 };
    HPEN framePen = CreatePen(PS_SOLID, 2, RGB(45, 70, 95));
    SelectObject(hdc, framePen);
    SelectObject(hdc, GetStockObject(NULL_BRUSH));
    Rectangle(hdc, videoFrame.left, videoFrame.top, videoFrame.right, videoFrame.bottom);
    DeleteObject(framePen);

    // 3. Egocentric Radar Corridor Panel (Top Right Panel)
    RECT radarBox = { 685, 63, r.right - 25, 235 };
    HBRUSH panelBrush = CreateSolidBrush(RGB(19, 23, 30));
    FillRect(hdc, &radarBox, panelBrush);

    HPEN borderPen = CreatePen(PS_SOLID, 2, RGB(50, 75, 105));
    SelectObject(hdc, borderPen);
    SelectObject(hdc, GetStockObject(NULL_BRUSH));
    Rectangle(hdc, radarBox.left, radarBox.top, radarBox.right, radarBox.bottom);

    SetTextColor(hdc, RGB(220, 240, 255));
    TextOutW(hdc, radarBox.left + 20, radarBox.top + 14, L"EGOCENTRIC SPATIAL CORRIDOR RADAR", 33);

    // Left Corridor Pill
    COLORREF leftColor = g_currentStatus.leftOccupied ? RGB(220, 55, 55) : RGB(28, 175, 95);
    HBRUSH bLeft = CreateSolidBrush(leftColor);
    RECT rL = { radarBox.left + 20, radarBox.top + 48, radarBox.left + 115, radarBox.top + 98 };
    FillRect(hdc, &rL, bLeft);
    DeleteObject(bLeft);
    SetTextColor(hdc, RGB(255, 255, 255));
    TextOutW(hdc, rL.left + 12, rL.top + 16, g_currentStatus.leftOccupied ? L"LEFT HAZ" : L"LEFT CLR", 8);

    // Center Corridor Pill
    COLORREF centerColor = g_currentStatus.centerOccupied ? RGB(235, 45, 45) : RGB(28, 175, 95);
    HBRUSH bCenter = CreateSolidBrush(centerColor);
    RECT rC = { radarBox.left + 125, radarBox.top + 48, radarBox.left + 235, radarBox.top + 98 };
    FillRect(hdc, &rC, bCenter);
    DeleteObject(bCenter);
    const wchar_t* centerTxt = g_currentStatus.centerOccupied ? L"CENTER HAZ!" : L"CENTER CLR";
    TextOutW(hdc, rC.left + 15, rC.top + 16, centerTxt, (int)wcslen(centerTxt));

    // Right Corridor Pill
    COLORREF rightColor = g_currentStatus.rightOccupied ? RGB(220, 55, 55) : RGB(28, 175, 95);
    HBRUSH bRight = CreateSolidBrush(rightColor);
    RECT rR = { radarBox.left + 245, radarBox.top + 48, radarBox.right - 20, radarBox.top + 98 };
    FillRect(hdc, &rR, bRight);
    DeleteObject(bRight);
    TextOutW(hdc, rR.left + 12, rR.top + 16, g_currentStatus.rightOccupied ? L"RIGHT HAZ" : L"RIGHT CLR", 9);

    // Recommended Navigation Command Banner
    COLORREF cmdColor = RGB(30, 140, 200);
    std::wstring cmdText = L"STATUS: CORRIDOR CLEAR - PROCEED AHEAD";
    if (g_currentStatus.recommendedCommand == NavigationCommand::STOP_IMMEDIATE) {
        cmdColor = RGB(215, 35, 35);
        cmdText = L"THREAT LVL " + std::to_wstring(g_currentStatus.threatLevel) + L": EMERGENCY STOP IMMEDIATELY!";
    } else if (g_currentStatus.recommendedCommand == NavigationCommand::MOVE_RIGHT) {
        cmdColor = RGB(230, 145, 30);
        cmdText = L"ACTION: TAKE " + std::to_wstring(g_currentStatus.recommendedSteps) + L" STEP(S) RIGHT (THREAT LVL " + std::to_wstring(g_currentStatus.threatLevel) + L")";
    } else if (g_currentStatus.recommendedCommand == NavigationCommand::MOVE_LEFT) {
        cmdColor = RGB(230, 145, 30);
        cmdText = L"ACTION: TAKE " + std::to_wstring(g_currentStatus.recommendedSteps) + L" STEP(S) LEFT (THREAT LVL " + std::to_wstring(g_currentStatus.threatLevel) + L")";
    }

    HBRUSH bCmd = CreateSolidBrush(cmdColor);
    RECT rCmd = { radarBox.left + 20, radarBox.top + 115, radarBox.right - 20, radarBox.top + 158 };
    FillRect(hdc, &rCmd, bCmd);
    DeleteObject(bCmd);

    SetTextColor(hdc, RGB(255, 255, 255));
    TextOutW(hdc, rCmd.left + 15, rCmd.top + 13, cmdText.c_str(), (int)cmdText.length());

    // 4. Real-Time Telemetry & Audio Log Console (Bottom Terminal Panel)
    RECT logBox = { 25, 562, r.right - 25, r.bottom - 20 };
    FillRect(hdc, &logBox, panelBrush);
    SelectObject(hdc, borderPen);
    SelectObject(hdc, GetStockObject(NULL_BRUSH));
    Rectangle(hdc, logBox.left, logBox.top, logBox.right, logBox.bottom);

    SetTextColor(hdc, RGB(140, 240, 180));
    std::wstring telemetryStr = L"AUDIO SAPI LOG: '" + g_lastSpokenPrompt + L"'   |   TRACKED HAZARDS: " + std::to_wstring(g_activeTracks.size()) + L"   |   STATUS: LIVE ACTIVE";
    TextOutW(hdc, logBox.left + 18, logBox.top + 16, telemetryStr.c_str(), (int)telemetryStr.length());

    DeleteObject(panelBrush);
    SelectObject(hdc, oldPen);
    DeleteObject(accentPen);
    DeleteObject(borderPen);
}

LRESULT CALLBACK WndProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    switch (msg) {
    case WM_CREATE:
    {
        InitTelemetrySocket();
        g_voice.Initialize();
        EnsureCameraOpen(hwnd);

        // Product Hardware Controls aligned cleanly beneath the Egocentric Radar Panel
        int btnX = 685, btnY = 315, btnW = 340, btnH = 42;
        CreateWindowW(L"BUTTON", L"Start / Restart Live Camera Feed", WS_VISIBLE | WS_CHILD | BS_PUSHBUTTON,
            btnX, btnY, btnW, btnH, hwnd, (HMENU)IDC_BTN_CAMERA_TOGGLE, NULL, NULL);
        CreateWindowW(L"BUTTON", L"Switch Hardware Camera (Cam 0 / Cam 1)", WS_VISIBLE | WS_CHILD | BS_PUSHBUTTON,
            btnX, btnY + 48, btnW, btnH, hwnd, (HMENU)IDC_BTN_CAMERA_SWITCH, NULL, NULL);
        CreateWindowW(L"BUTTON", L"Toggle SAPI Voice Alerts (Mute/Unmute)", WS_VISIBLE | WS_CHILD | BS_PUSHBUTTON,
            btnX, btnY + 96, btnW, btnH, hwnd, (HMENU)IDC_BTN_MUTE, NULL, NULL);
        CreateWindowW(L"BUTTON", L"Speech Rate: Normal (160 WPM)", WS_VISIBLE | WS_CHILD | BS_PUSHBUTTON,
            btnX, btnY + 144, btnW, btnH, hwnd, (HMENU)IDC_BTN_SPEECH_RATE, NULL, NULL);
        CreateWindowW(L"BUTTON", L"Run Hardware & QA Verification Suite", WS_VISIBLE | WS_CHILD | BS_PUSHBUTTON,
            btnX, btnY + 192, btnW, btnH, hwnd, (HMENU)IDC_BTN_VERIFY, NULL, NULL);

        SetTimer(hwnd, ID_TIMER_FRAME, 33, NULL); // ~30 FPS vision update tick
        break;
    }
    case WM_COMMAND:
    {
        int id = LOWORD(wParam);
        if (id == IDC_BTN_CAMERA_TOGGLE) {
            if (g_pCapture) {
                g_pCapture->release();
                delete g_pCapture;
                g_pCapture = nullptr;
            }
            EnsureCameraOpen(hwnd);
            if (g_cameraActive) {
                g_voice.SpeakAlert(L"Live camera feed active.");
            } else {
                MessageBoxW(hwnd, L"Could not connect to physical webcam.", L"BlindAssistant - Camera Notice", MB_OK | MB_ICONWARNING);
            }
        } else if (id == IDC_BTN_CAMERA_SWITCH) {
            g_cameraIndex = (g_cameraIndex == 0) ? 1 : 0;
            if (g_pCapture) {
                g_pCapture->release();
                delete g_pCapture;
                g_pCapture = nullptr;
            }
            EnsureCameraOpen(hwnd);
            std::wstringstream ss;
            ss << L"Switched to Camera Index " << g_cameraIndex;
            g_voice.SpeakAlert(ss.str());
        } else if (id == IDC_BTN_MUTE) {
            bool current = g_voice.IsMuted();
            g_voice.SetMuted(!current);
            SetWindowTextW((HWND)lParam, !current ? L"Audio Muted (Click to Unmute)" : L"Toggle SAPI Voice Alerts (Mute/Unmute)");
        } else if (id == IDC_BTN_SPEECH_RATE) {
            g_fastSpeechRate = !g_fastSpeechRate;
            g_voice.SetSpeechRate(g_fastSpeechRate ? 185 : 160);
            SetWindowTextW((HWND)lParam, g_fastSpeechRate ? L"Speech Rate: Fast (185 WPM)" : L"Speech Rate: Normal (160 WPM)");
            g_voice.SpeakAlert(g_fastSpeechRate ? L"Fast speech mode." : L"Normal speech mode.");
        } else if (id == IDC_BTN_VERIFY) {
            auto report = VerifyPipeline::RunComprehensiveQA();
            MessageBoxA(hwnd, report.summaryLog.c_str(), "BlindAssistant - Automated Hardware & QA Verification",
                MB_OK | (report.passedAllChecks ? MB_ICONINFORMATION : MB_ICONWARNING));
        }
        break;
    }
    case WM_KEYDOWN:
    {
        // Universal Hardware Keyboard Hotkeys for Visually Impaired Users
        if (wParam == VK_SPACE) {
            std::wstringstream ss;
            ss << L"Status check: " << g_currentStatus.voicePrompt << L" Active hazards: " << g_activeTracks.size();
            g_voice.SpeakAlert(ss.str(), AlertPriority::WARNING);
        } else if (wParam == 'M') {
            bool current = g_voice.IsMuted();
            g_voice.SetMuted(!current);
            g_voice.SpeakAlert(!current ? L"Audio Muted" : L"Audio Unmuted");
        } else if (wParam == 'R') {
            g_fastSpeechRate = !g_fastSpeechRate;
            g_voice.SetSpeechRate(g_fastSpeechRate ? 185 : 160);
            g_voice.SpeakAlert(g_fastSpeechRate ? L"Fast speech mode" : L"Normal speech mode");
        } else if (wParam == 'C') {
            PostMessage(hwnd, WM_COMMAND, IDC_BTN_CAMERA_SWITCH, 0);
        }
        break;
    }
    case WM_TIMER:
    {
        if (wParam == ID_TIMER_FRAME) {
            ProcessNextNavigationFrame(hwnd);
        }
        break;
    }
    case WM_ERASEBKGND:
        return 1; // Prevent background erase flash (Zero Flicker)

    case WM_PAINT:
    {
        PAINTSTRUCT ps;
        HDC hdc = BeginPaint(hwnd, &ps);
        RECT r;
        GetClientRect(hwnd, &r);
        int w = r.right - r.left;
        int h = r.bottom - r.top;

        // True Double-Buffering Offscreen Memory DC (Eliminates Screen Flickering)
        HDC memDC = CreateCompatibleDC(hdc);
        HBITMAP memBitmap = CreateCompatibleBitmap(hdc, w, h);
        HBITMAP oldBitmap = (HBITMAP)SelectObject(memDC, memBitmap);

        HBRUSH bgBrush = CreateSolidBrush(RGB(11, 15, 21));
        FillRect(memDC, &r, bgBrush);
        DeleteObject(bgBrush);

        RECT videoRect = { 25, 65, 665, 545 };
        DrawMatToHDC(memDC, g_currentFrame, videoRect);
        DrawCyberCockpitHUD(memDC, r);

        // Single atomic bit-block transfer to physical window (60 FPS Smooth)
        BitBlt(hdc, 0, 0, w, h, memDC, 0, 0, SRCCOPY);

        SelectObject(memDC, oldBitmap);
        DeleteObject(memBitmap);
        DeleteDC(memDC);

        EndPaint(hwnd, &ps);
        break;
    }
    case WM_DESTROY:
        KillTimer(hwnd, ID_TIMER_FRAME);
        ShutdownTelemetrySocket();
        if (g_pCapture) {
            g_pCapture->release();
            delete g_pCapture;
            g_pCapture = nullptr;
        }
        PostQuitMessage(0);
        break;
    default:
        return DefWindowProcW(hwnd, msg, wParam, lParam);
    }
    return 0;
}

int WINAPI wWinMain(HINSTANCE hInstance, HINSTANCE hPrevInstance, LPWSTR lpCmdLine, int nCmdShow) {
    std::wstring cmdLine(lpCmdLine);
    if (cmdLine.find(L"--verify") != std::wstring::npos) {
        auto report = VerifyPipeline::RunComprehensiveQA();
        OutputDebugStringA(report.summaryLog.c_str());
        AttachConsole(ATTACH_PARENT_PROCESS);
        HANDLE hOut = GetStdHandle(STD_OUTPUT_HANDLE);
        if (hOut && hOut != INVALID_HANDLE_VALUE) {
            DWORD written = 0;
            WriteConsoleA(hOut, "\n", 1, &written, NULL);
            WriteConsoleA(hOut, report.summaryLog.c_str(), (DWORD)report.summaryLog.length(), &written, NULL);
        }
        return report.passedAllChecks ? 0 : 1;
    }

    INITCOMMONCONTROLSEX icex;
    icex.dwSize = sizeof(INITCOMMONCONTROLSEX);
    icex.dwICC = ICC_STANDARD_CLASSES;
    InitCommonControlsEx(&icex);

    WNDCLASSW wc = { 0 };
    wc.lpfnWndProc = WndProc;
    wc.hInstance = hInstance;
    wc.lpszClassName = L"BlindAssistantClass";
    wc.hCursor = LoadCursor(NULL, IDC_ARROW);
    RegisterClassW(&wc);

    HWND hwnd = CreateWindowW(L"BlindAssistantClass", L"DRDO BlindAssistant VC++ - Real Industry Product Assistive Vision & Navigation Platform",
        WS_OVERLAPPEDWINDOW, 80, 40, 1040, 680, NULL, NULL, hInstance, NULL);

    ShowWindow(hwnd, nCmdShow);
    UpdateWindow(hwnd);

    MSG msg;
    while (GetMessage(&msg, NULL, 0, 0)) {
        TranslateMessage(&msg);
        DispatchMessage(&msg);
    }
    return (int)msg.wParam;
}
