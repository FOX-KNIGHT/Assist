// VoiceGuidance.cpp - Windows SAPI 5 Audio Guidance Implementation
// BlindAssistant VC++ - Assistive Vision & Navigation Platform

#include "VoiceGuidance.h"
#include <algorithm>
#include <cmath>
#include <thread>
#include <vector>
#ifdef _WIN32
#include <mmsystem.h>
#pragma comment(lib, "winmm.lib")
#else
#include <cstdlib>
#include <chrono>
#include <iostream>
#include <unistd.h>
#include <csignal>
#include <sys/wait.h>
#endif

#ifndef _WIN32
static uint64_t GetTickCount64_Fallback() {
    auto now = std::chrono::steady_clock::now();
    return std::chrono::duration_cast<std::chrono::milliseconds>(now.time_since_epoch()).count();
}
#endif

VoiceGuidance::VoiceGuidance()
#ifdef _WIN32
    : m_pVoice(nullptr), m_hWaveOut(nullptr), m_initialized(false), m_muted(false), m_wpm(160),
#else
    : m_initialized(false), m_muted(false), m_wpm(160),
#endif
      m_lastSpeakTickCount(0), m_lastPriority(AlertPriority::ROUTINE) {
}

VoiceGuidance::~VoiceGuidance() {
#ifdef _WIN32
    if (m_pVoice) {
        m_pVoice->Release();
        m_pVoice = nullptr;
    }
    if (m_hWaveOut) {
        // BUG-77 fix: release the persistent beep device opened in Initialize(). A beep thread
        // could in principle still be mid-playback here; waveOutClose() on a device with a
        // pending buffer fails gracefully (returns WAVERR_STILLPLAYING) rather than crashing, and
        // this destructor only ever runs at process shutdown, same lifetime as m_pVoice above.
        waveOutClose(m_hWaveOut);
        m_hWaveOut = nullptr;
    }
    CoUninitialize();
#endif
}

bool VoiceGuidance::Initialize() {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (m_initialized) return true;

#ifdef _WIN32
    HRESULT hr = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
    if (FAILED(hr) && hr != RPC_E_CHANGED_MODE) {
        return false;
    }

    hr = CoCreateInstance(CLSID_SpVoice, NULL, CLSCTX_ALL, IID_ISpVoice, (void**)&m_pVoice);
    if (SUCCEEDED(hr) && m_pVoice) {
        m_initialized = true;
        SetSpeechRate(m_wpm); // Sync with UI default (160 WPM)

        // BUG-77 fix: open the sonar-beep device once, here, instead of once per beep inside
        // PlaySonarWarning. Format matches what that function has always written: 16-bit stereo
        // PCM at 44.1kHz (block align 4, avg bytes/sec 44100*4).
        WAVEFORMATEX wfx = { WAVE_FORMAT_PCM, 2, 44100, 44100 * 4, 4, 16, 0 };
        if (waveOutOpen(&m_hWaveOut, WAVE_MAPPER, &wfx, 0, 0, CALLBACK_NULL) != MMSYSERR_NOERROR) {
            // Deliberately not a hard failure: SAPI speech (the primary channel) is already up.
            // PlaySonarWarning checks m_hWaveOut before using it and simply skips the earcon —
            // same fail-cautious-but-keep-running pattern the rest of this codebase uses (e.g.
            // TTSMixer.offline_engine on the Python side) rather than taking guidance offline
            // entirely because one secondary output device didn't open.
            m_hWaveOut = nullptr;
        }
        return true;
    }
    return false;
#else
    m_initialized = true;
    // Deep-scan fix: SpeakAlert below fork()s a child per utterance instead of going through a
    // shell (see that function for why). SIG_IGN on SIGCHLD tells the kernel to reap those
    // children automatically as they exit, so a process meant to run for hours doesn't slowly
    // accumulate zombie processes, one per spoken alert, for the rest of its uptime.
    signal(SIGCHLD, SIG_IGN);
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

    // Intelligent Human-Like Speech Gating:
    // 1. Never repeatedly nag "Corridor clear ahead." once already spoken
    if (message == L"Corridor clear ahead." && m_lastSpokenMessage == L"Corridor clear ahead.") {
        if ((now - m_lastSpeakTickCount) < 20000) { // Only remind once every 20 seconds if still clear
            return;
        }
    }

    // 2. Extract core semantic instruction (first sentence up to '.' or first 18 chars)
    size_t dotPos = message.find(L'.');
    std::wstring coreInstruction = (dotPos != std::wstring::npos) ? message.substr(0, dotPos) : message;
    size_t lastDotPos = m_lastSpokenMessage.find(L'.');
    std::wstring lastCoreInstruction = (lastDotPos != std::wstring::npos) ? m_lastSpokenMessage.substr(0, lastDotPos) : m_lastSpokenMessage;

    // 3. If the core instruction is identical (e.g. "Take 2 steps Right"), don't nag every 2 seconds!
    // Require 10 seconds before reminding the user of the exact same evasion instruction.
#ifdef _WIN32
    ULONGLONG requiredCooldownMs = 3800;
#else
    uint64_t requiredCooldownMs = 3800;
#endif
    if (priority == AlertPriority::CRITICAL_EMERGENCY) {
        requiredCooldownMs = 2200; // Emergency alert calm interval
    } else if (coreInstruction == lastCoreInstruction && !coreInstruction.empty()) {
        requiredCooldownMs = 10000; // 10-second calm window for same instruction
    } else if (priority == AlertPriority::WARNING) {
        requiredCooldownMs = 2800; // New warning state change
    }

    // Check if SAPI is currently in the middle of speaking a sentence
#ifdef _WIN32
    SPVOICESTATUS status;
    bool isSpeaking = false;
    if (SUCCEEDED(m_pVoice->GetStatus(&status, NULL))) {
        isSpeaking = (status.dwRunningState == SPRS_IS_SPEAKING);
    }

    // If currently speaking a sentence, DO NOT interrupt it unless this is a Level 4 EMERGENCY
    if (isSpeaking && priority != AlertPriority::CRITICAL_EMERGENCY) {
        return;
    }
#endif

    // If calm interval has not elapsed and it's not a higher emergency priority, stay silent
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

#ifdef _WIN32
    // Only purge SAPI queue immediately if this is an emergency preemption
    DWORD flags = SPF_ASYNC;
    if (priority == AlertPriority::CRITICAL_EMERGENCY) {
        flags |= SPF_PURGEBEFORESPEAK;
    }

    m_pVoice->Speak(message.c_str(), flags, NULL);
#else
    // Fallback to espeak-ng on Linux.
    // Deep-scan fix: this used to build a shell command string by concatenating the spoken text
    // straight into it ("espeak-ng -s <rate> \"" + message + "\" &") and hand the whole thing to
    // std::system(). Any message containing a double-quote, backtick, $(), ;, |, or & would at
    // minimum break the command (truncated at the quote, nothing spoken) — and if any text this
    // device ever speaks can be influenced by something other than this file's own hardcoded
    // strings (a VLM description, a value relayed through the Python voice-query path, an object
    // label from an upstream model), it is a real shell command injection into a process running
    // on the assistive device itself. fork()+execlp() passes the text as a single argv element —
    // no shell ever parses it, so there is nothing in the message that can be interpreted as
    // shell syntax regardless of what characters it contains.
    std::string narrowMessage(message.begin(), message.end()); // simplistic wide->narrow conversion
    pid_t pid = fork();
    if (pid == 0) {
        // Child: exec espeak-ng directly, no shell in between. _exit (not exit) so we never run
        // any of the parent's cleanup/destructor logic twice if exec somehow fails.
        execlp("espeak-ng", "espeak-ng", "-s", std::to_string(m_wpm).c_str(), narrowMessage.c_str(), (char*)nullptr);
        _exit(127);
    }
    // Parent: intentionally don't wait, matching the original's non-blocking "&" behaviour —
    // SpeakAlert must return immediately. Initialize() sets SIGCHLD to SIG_IGN so the child is
    // reaped by the kernel without becoming a zombie, whether pid > 0 (fork succeeded) or the
    // fork() call itself failed (pid < 0, nothing to reap).
#endif
    m_lastSpeakTickCount = now;
    m_lastSpokenMessage = message;
    m_lastPriority = priority;
}

void VoiceGuidance::PlaySonarWarning(float distanceMeters, float azimuthDeg) {
    if (m_muted || distanceMeters > 2.5f) return;
    
    // Throttle beeps to prevent thread spam
#ifdef _WIN32
    ULONGLONG now = GetTickCount64();
    static ULONGLONG lastBeepTime = 0;
#else
    uint64_t now = GetTickCount64_Fallback();
    static uint64_t lastBeepTime = 0;
#endif
    if (now - lastBeepTime < 150) return;
    lastBeepTime = now;

    // Acoustic Sonar Earcon: pitch scales inversely with distance
    uint32_t freq = (uint32_t)(1000.0f + ((std::max)(0.0f, 2.0f - distanceMeters) * 800.0f));
    uint32_t dur = (distanceMeters < 1.0f) ? 120 : 60;
    
    // BUG-77 fix: this thread used to waveOutOpen() its own device and waveOutClose() it again
    // ~60-130ms later — every single beep, up to once per 150ms. It now reuses the single handle
    // Initialize() opened for the process's lifetime; see VoiceGuidance.h for why this takes its
    // own m_waveOutMutex rather than the m_mutex SpeakAlert holds.
    std::thread([this, freq, dur, azimuthDeg]() {
#ifdef _WIN32
        std::lock_guard<std::mutex> waveLock(m_waveOutMutex);
        if (!m_hWaveOut) return; // Initialize()'s waveOutOpen failed; earcon skipped, not fatal.

        float pan = (std::max)(-1.0f, (std::min)(1.0f, azimuthDeg / 90.0f));
        float leftVol = pan < 0.0f ? 1.0f : 1.0f - pan;
        float rightVol = pan > 0.0f ? 1.0f : 1.0f + pan;

        int samples = (44100 * dur) / 1000;
        std::vector<short> buffer(samples * 2);
        for (int i = 0; i < samples; ++i) {
            float t = (float)i / 44100.0f;
            short val = (short)(sin(t * freq * 2.0f * 3.14159265f) * 16000.0f);
            
            // Apply exponential envelope to avoid clicks
            float env = 1.0f;
            if (i < 441) env = i / 441.0f; // 10ms fade in
            else if (i > samples - 441) env = (samples - i) / 441.0f; // 10ms fade out

            buffer[i * 2] = (short)(val * leftVol * env);
            buffer[i * 2 + 1] = (short)(val * rightVol * env);
        }

        WAVEHDR header = { 0 };
        header.lpData = (LPSTR)buffer.data();
        header.dwBufferLength = samples * 4;

        if (waveOutPrepareHeader(m_hWaveOut, &header, sizeof(WAVEHDR)) != MMSYSERR_NOERROR) return;

        // BUG-77 fix: the original never checked this. Sleeping for `dur` after a write that
        // never started would hold m_waveOutMutex for the full beep duration for no reason, and
        // still call waveOutUnprepareHeader on a header the device never accepted.
        if (waveOutWrite(m_hWaveOut, &header, sizeof(WAVEHDR)) == MMSYSERR_NOERROR) {
            Sleep(dur + 10);
        }

        waveOutUnprepareHeader(m_hWaveOut, &header, sizeof(WAVEHDR));
#else
        // Basic Linux ALSA/beep fallback stub
        std::cout << "[SONAR BEEP] Freq: " << freq << "Hz Dur: " << dur << "ms" << std::endl;
        std::string cmd = "beep -f " + std::to_string(freq) + " -l " + std::to_string(dur);
        std::system(cmd.c_str());
#endif
    }).detach();
}

void VoiceGuidance::SetSpeechRate(int wpm) {
    m_wpm = (std::max)(120, (std::min)(300, wpm));
    if (m_initialized) {
#ifdef _WIN32
        if (m_pVoice) {
            // Map WPM [120..300] to SAPI rate [-4..+6]
            int sapiRate = (m_wpm - 160) / 20;
            sapiRate = (std::max)(-4, (std::min)(8, sapiRate));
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
