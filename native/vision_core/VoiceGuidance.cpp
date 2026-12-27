// VoiceGuidance.cpp - Cross-platform Audio Guidance Implementation
// Windows: SAPI 5 + waveOut; macOS: say + afplay; Linux: espeak-ng + aplay.

#include "VoiceGuidance.h"
#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <thread>
#include <vector>
#ifdef _WIN32
#include <mmsystem.h>
#pragma comment(lib, "winmm.lib")
#else
#include <chrono>
#include <codecvt>
#include <cstdlib>
#include <fcntl.h>
#include <iostream>
#include <locale>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>
extern char** environ;
#endif

#ifndef _WIN32
static uint64_t GetTickCount64_Fallback() {
    auto now = std::chrono::steady_clock::now();
    return std::chrono::duration_cast<std::chrono::milliseconds>(now.time_since_epoch()).count();
}

static std::string WideToUtf8(const std::wstring& input) {
    std::string out;
    out.reserve(input.size());
    for (wchar_t ch : input) {
        uint32_t cp = static_cast<uint32_t>(ch);
        if (cp < 0x80) {
            out.push_back(static_cast<char>(cp));
        } else if (cp < 0x800) {
            out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else if (cp < 0x10000) {
            out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else {
            out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        }
    }
    return out;
}

static bool SpawnAndReap(const char* prog, std::vector<std::string> args, const std::string& unlinkAfter = "") {
    std::vector<char*> argv;
    argv.reserve(args.size() + 1);
    for (auto& s : args) argv.push_back(s.data());
    argv.push_back(nullptr);

    pid_t pid = -1;
    int rc = posix_spawnp(&pid, prog, nullptr, nullptr, argv.data(), environ);
    if (rc != 0 || pid <= 0) {
        if (!unlinkAfter.empty()) {
            unlink(unlinkAfter.c_str());
        }
        return false;
    }
    std::thread([pid, unlinkAfter]() {
        int status = 0;
        while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
        if (!unlinkAfter.empty()) {
            unlink(unlinkAfter.c_str());
        }
    }).detach();
    return true;
}
#endif

VoiceGuidance::VoiceGuidance()
#ifdef _WIN32
    : m_pVoice(nullptr), m_hWaveOut(nullptr), m_comInitialized(false), m_shuttingDown(false), m_initialized(false), m_muted(false), m_wpm(160),
#else
    : m_shuttingDown(false), m_initialized(false), m_muted(false), m_wpm(160),
#endif
      m_lastSpeakTickCount(0), m_lastPriority(AlertPriority::ROUTINE) {
}

VoiceGuidance::~VoiceGuidance() {
    m_shuttingDown.store(true);
    if (m_sonarFuture.valid()) {
        m_sonarFuture.wait();
    }
#ifdef _WIN32
    if (m_pVoice) {
        m_pVoice->Release();
        m_pVoice = nullptr;
    }
    if (m_hWaveOut) {
        waveOutReset(m_hWaveOut);
        waveOutClose(m_hWaveOut);
        m_hWaveOut = nullptr;
    }
    if (m_comInitialized) {
        CoUninitialize();
        m_comInitialized = false;
    }
#endif
}

bool VoiceGuidance::Initialize() {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (m_initialized) return true;

#ifdef _WIN32
    HRESULT hr = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
    if (hr == S_OK || hr == S_FALSE) {
        m_comInitialized = true;
    } else if (hr != RPC_E_CHANGED_MODE) {
        return false;
    }

    hr = CoCreateInstance(CLSID_SpVoice, NULL, CLSCTX_ALL, IID_ISpVoice, (void**)&m_pVoice);
    if (SUCCEEDED(hr) && m_pVoice) {
        m_initialized = true;
        int sapiRate = (std::max)(-4, (std::min)(7, (m_wpm - 160) / 20));
        m_pVoice->SetRate(sapiRate);

        WAVEFORMATEX wfx = { WAVE_FORMAT_PCM, 2, 44100, 44100 * 4, 4, 16, 0 };
        if (waveOutOpen(&m_hWaveOut, WAVE_MAPPER, &wfx, 0, 0, CALLBACK_NULL) != MMSYSERR_NOERROR) {
            m_hWaveOut = nullptr;
        }
        return true;
    }
    return false;
#else
    // Do NOT override process-wide SIGCHLD; SpawnAndReap waits on each child explicitly.
    m_initialized = true;
    return true;
#endif
}

void VoiceGuidance::SpeakAlert(const std::wstring& message, AlertPriority priority) {
    std::lock_guard<std::mutex> lock(m_mutex);

#ifdef _WIN32
    if (m_muted || !m_initialized || !m_pVoice || message.empty()) return;
    ULONGLONG now = GetTickCount64();
#else
    if (m_muted || !m_initialized || message.empty()) return;
    uint64_t now = GetTickCount64_Fallback();
#endif

    if (message == L"Corridor clear ahead." && m_lastSpokenMessage == L"Corridor clear ahead.") {
        if ((now - m_lastSpeakTickCount) < 20000) {
            return;
        }
    }

    size_t dotPos = message.find(L'.');
    std::wstring coreInstruction = (dotPos != std::wstring::npos) ? message.substr(0, dotPos) : message;
    size_t lastDotPos = m_lastSpokenMessage.find(L'.');
    std::wstring lastCoreInstruction = (lastDotPos != std::wstring::npos) ? m_lastSpokenMessage.substr(0, lastDotPos) : m_lastSpokenMessage;

#ifdef _WIN32
    ULONGLONG requiredCooldownMs = 3800;
#else
    uint64_t requiredCooldownMs = 3800;
#endif
    if (priority == AlertPriority::CRITICAL_EMERGENCY) {
        requiredCooldownMs = 2200;
    } else if (coreInstruction == lastCoreInstruction && !coreInstruction.empty()) {
        requiredCooldownMs = 10000;
    } else if (priority == AlertPriority::WARNING) {
        requiredCooldownMs = 2800;
    }

#ifdef _WIN32
    SPVOICESTATUS status;
    bool isSpeaking = false;
    if (SUCCEEDED(m_pVoice->GetStatus(&status, NULL))) {
        isSpeaking = (status.dwRunningState == SPRS_IS_SPEAKING);
    }
    if (isSpeaking && priority != AlertPriority::CRITICAL_EMERGENCY) {
        return;
    }
#endif

    if ((now - m_lastSpeakTickCount) < requiredCooldownMs && priority <= m_lastPriority) {
        return;
    }

    SpokenLogEntry entry;
    entry.message = message;
    entry.priority = priority;
#ifdef _WIN32
    GetLocalTime(&entry.timestamp);
#else
    entry.timestamp = now;
#endif
    m_logHistory.push_back(entry);
    if (m_logHistory.size() > 50) {
        m_logHistory.erase(m_logHistory.begin());
    }

    bool launched = false;
#ifdef _WIN32
    DWORD flags = SPF_ASYNC;
    if (priority == AlertPriority::CRITICAL_EMERGENCY) {
        flags |= SPF_PURGEBEFORESPEAK;
    }
    launched = SUCCEEDED(m_pVoice->Speak(message.c_str(), flags, NULL));
#else
    std::string utf8Message = WideToUtf8(message);
    std::string rate = std::to_string(m_wpm);
#ifdef __APPLE__
    launched = SpawnAndReap("say", {"say", "-r", rate, "--", utf8Message});
#else
    launched = SpawnAndReap("espeak-ng", {"espeak-ng", "-s", rate, "--", utf8Message});
#endif
#endif
    if (launched) {
        m_lastSpeakTickCount = now;
        m_lastSpokenMessage = message;
        m_lastPriority = priority;
    }
}

void VoiceGuidance::PlaySonarWarning(float distanceMeters, float azimuthDeg) {
    if (m_muted || m_shuttingDown.load() || distanceMeters > 2.5f) return;

#ifdef _WIN32
    ULONGLONG now = GetTickCount64();
    static std::atomic<ULONGLONG> lastBeepTime{0};
#else
    uint64_t now = GetTickCount64_Fallback();
    static std::atomic<uint64_t> lastBeepTime{0};
#endif
    auto prev = lastBeepTime.load();
    if (now - prev < 150) return;
    if (!lastBeepTime.compare_exchange_strong(prev, now)) return;

    uint32_t freq = (uint32_t)(1000.0f + ((std::max)(0.0f, 2.0f - distanceMeters) * 800.0f));
    uint32_t dur = (distanceMeters < 1.0f) ? 120 : 60;

    if (m_sonarFuture.valid()) {
        if (m_sonarFuture.wait_for(std::chrono::milliseconds(0)) != std::future_status::ready) {
            return;
        }
    }

    m_sonarFuture = std::async(std::launch::async, [this, freq, dur, azimuthDeg]() {
        if (m_shuttingDown.load()) return;
#ifdef _WIN32
        std::lock_guard<std::mutex> waveLock(m_waveOutMutex);
        if (!m_hWaveOut || m_shuttingDown.load()) return;

        float pan = (std::max)(-1.0f, (std::min)(1.0f, azimuthDeg / 90.0f));
        float leftVol = pan < 0.0f ? 1.0f : 1.0f - pan;
        float rightVol = pan > 0.0f ? 1.0f : 1.0f + pan;

        int samples = (44100 * dur) / 1000;
        std::vector<short> buffer(samples * 2);
        for (int i = 0; i < samples; ++i) {
            float t = (float)i / 44100.0f;
            short val = (short)(sin(t * freq * 2.0f * 3.14159265f) * 16000.0f);

            float env = 1.0f;
            if (i < 441) env = i / 441.0f;
            else if (i > samples - 441) env = (samples - i) / 441.0f;

            buffer[i * 2] = (short)(val * leftVol * env);
            buffer[i * 2 + 1] = (short)(val * rightVol * env);
        }

        WAVEHDR header = { 0 };
        header.lpData = (LPSTR)buffer.data();
        header.dwBufferLength = samples * 4;

        if (waveOutPrepareHeader(m_hWaveOut, &header, sizeof(WAVEHDR)) != MMSYSERR_NOERROR) return;

        if (waveOutWrite(m_hWaveOut, &header, sizeof(WAVEHDR)) == MMSYSERR_NOERROR) {
            Sleep(dur + 10);
        }

        waveOutUnprepareHeader(m_hWaveOut, &header, sizeof(WAVEHDR));
#else
        std::lock_guard<std::mutex> waveLock(m_waveOutMutex);
        if (m_shuttingDown.load()) return;
        float pan = (std::max)(-1.0f, (std::min)(1.0f, azimuthDeg / 90.0f));
        float leftVol = pan < 0.0f ? 1.0f : 1.0f - pan;
        float rightVol = pan > 0.0f ? 1.0f : 1.0f + pan;

        uint32_t sampleRate = 44100;
        uint32_t numSamples = (sampleRate * dur) / 1000;
        uint32_t dataBytes = numSamples * 4;
        uint32_t riffSize = 36 + dataBytes;

        char tmpl[] = "/tmp/blind_sonar_XXXXXX.wav";
        int fd = mkstemps(tmpl, 4);
        if (fd < 0) return;
        close(fd);
        std::string tmpPath(tmpl);

        std::ofstream wav(tmpPath, std::ios::binary | std::ios::trunc);
        if (!wav) {
            unlink(tmpPath.c_str());
            return;
        }
        auto writeU32 = [&](uint32_t v) { wav.write(reinterpret_cast<const char*>(&v), 4); };
        auto writeU16 = [&](uint16_t v) { wav.write(reinterpret_cast<const char*>(&v), 2); };
        wav.write("RIFF", 4); writeU32(riffSize); wav.write("WAVE", 4);
        wav.write("fmt ", 4); writeU32(16); writeU16(1); writeU16(2);
        writeU32(sampleRate); writeU32(sampleRate * 4); writeU16(4); writeU16(16);
        wav.write("data", 4); writeU32(dataBytes);
        for (uint32_t i = 0; i < numSamples; ++i) {
            float t = (float)i / (float)sampleRate;
            float env = 1.0f;
            if (i < 441) env = i / 441.0f;
            else if (i > numSamples - 441) env = (numSamples - i) / 441.0f;
            float sample = std::sin(t * (float)freq * 2.0f * 3.14159265f) * 14000.0f * env;
            int16_t l = (int16_t)(sample * leftVol);
            int16_t r = (int16_t)(sample * rightVol);
            wav.write(reinterpret_cast<const char*>(&l), 2);
            wav.write(reinterpret_cast<const char*>(&r), 2);
        }
        wav.close();

#ifdef __APPLE__
        SpawnAndReap("afplay", {"afplay", tmpPath}, tmpPath);
#else
        SpawnAndReap("aplay", {"aplay", "-q", tmpPath}, tmpPath);
#endif
#endif
    });
}

void VoiceGuidance::SetSpeechRate(int wpm) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_wpm = (std::max)(120, (std::min)(300, wpm));
    if (m_initialized) {
#ifdef _WIN32
        if (m_pVoice) {
            // Map WPM [120..300] to SAPI rate [-2..+7] (clamped to [-4..+7])
            int sapiRate = (m_wpm - 160) / 20;
            sapiRate = (std::max)(-4, (std::min)(7, sapiRate));
            m_pVoice->SetRate(sapiRate);
        }
#endif
    }
}

void VoiceGuidance::SetMuted(bool muted) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_muted = muted;
}

bool VoiceGuidance::IsMuted() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_muted;
}

std::vector<SpokenLogEntry> VoiceGuidance::GetRecentLogs(size_t maxCount) const {
    std::lock_guard<std::mutex> lock(m_mutex);
    size_t count = (std::min)(maxCount, m_logHistory.size());
    return std::vector<SpokenLogEntry>(m_logHistory.end() - count, m_logHistory.end());
}
