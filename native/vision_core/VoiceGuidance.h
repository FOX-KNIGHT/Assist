// VoiceGuidance.h - Windows SAPI 5 Audio Guidance Subsystem
// BlindAssistant VC++ - Assistive Vision & Navigation Platform

#pragma once
#ifdef _WIN32
#include <windows.h>
#include <sapi.h>
#else
#include <cstdint>
#endif

#include <atomic>
#include <future>
#include <string>
#include <vector>
#include <mutex>

enum class AlertPriority {
    ROUTINE = 0,
    WARNING = 1,
    CRITICAL_EMERGENCY = 2
};

struct SpokenLogEntry {
    std::wstring message;
    AlertPriority priority;
#ifdef _WIN32
    SYSTEMTIME timestamp;
#else
    uint64_t timestamp;
#endif
};

class VoiceGuidance {
public:
    VoiceGuidance();
    ~VoiceGuidance();

    bool Initialize();
    void SpeakAlert(const std::wstring& message, AlertPriority priority = AlertPriority::ROUTINE);
    void PlaySonarWarning(float distanceMeters, float azimuthDeg = 0.0f); // Real-world acoustic warning pulse before speech
    void SetSpeechRate(int wpm); // 120 to 300 WPM
    void SetMuted(bool muted);
    bool IsMuted() const;
    std::vector<SpokenLogEntry> GetRecentLogs(size_t maxCount = 10) const;

private:
#ifdef _WIN32
    ISpVoice* m_pVoice;
    HWAVEOUT m_hWaveOut;
    bool m_comInitialized;
#endif
    std::atomic<bool> m_shuttingDown;
    std::future<void> m_sonarFuture;
    bool m_initialized;
    bool m_muted;
    int m_wpm;
#ifdef _WIN32
    ULONGLONG m_lastSpeakTickCount;
#else
    uint64_t m_lastSpeakTickCount;
#endif
    std::wstring m_lastSpokenMessage;
    AlertPriority m_lastPriority;
    mutable std::mutex m_mutex;
    // Separate from m_mutex deliberately: SpeakAlert (SAPI, returns ~immediately under
    // SPF_ASYNC) and the sonar beep (holds its lock for the beep's ~60-130ms playback) must stay
    // independent, exactly as they were when each beep had its own private device — sharing
    // m_mutex would make every beep block SpeakAlert for up to 130ms, a coupling that did not
    // exist before and that this fix must not introduce.
    mutable std::mutex m_waveOutMutex;
    std::vector<SpokenLogEntry> m_logHistory;
};
