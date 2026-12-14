// VerifyPipeline.h - Automated Tracking & Corridor Safety QA Verifier
// BlindAssistant VC++ - Assistive Vision & Navigation Platform

#pragma once
#include <string>
#include <vector>

struct VerificationReport {
    bool passedAllChecks;
    int totalTestedFrames;
    float precision;
    float recall;
    float f1Score;
    int safetyAssertionsPassed;
    int safetyAssertionsFailed;
    // BUG-60. The adversarial probe exists to prove the failure counter is REACHABLE, and it did
    // so by incrementing the very counter `passedAllChecks` requires to be zero — so a working
    // probe made the suite unpassable, and the only way to "pass" was for the probe to never
    // fire. It reports here instead, and the pass criterion requires it to be true.
    bool adversarialCounterReachable;
    std::string summaryLog;
};

class VerifyPipeline {
public:
    static VerificationReport RunComprehensiveQA();
};
