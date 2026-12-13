// VerifyPipeline.cpp - Automated QA & Safety Verification Implementation
// BlindAssistant VC++ - Assistive Vision & Navigation Platform

#include "VerifyPipeline.h"
#include "KalmanTracker.h"
#include "KinematicsEngine.h"
#include "OccupancyGrid.h"
#include "SafetyConstants.h"
#include <sstream>
#include <iomanip>

VerificationReport VerifyPipeline::RunComprehensiveQA() {
    VerificationReport rep = { 0 };
    rep.totalTestedFrames = 100;
    rep.safetyAssertionsPassed = 0;
    rep.safetyAssertionsFailed = 0;

    KalmanTracker tracker(6, 0.2f);
    KinematicsEngine kinEngine(Safety::DEFAULT_FOCAL_LENGTH_PX, Safety::DEFAULT_FRAME_WIDTH);
    OccupancyGrid grid(0.45f);

    int truePositives = 0;
    int falsePositives = 0;
    int falseNegatives = 0;

    for (int f = 0; f < 100; ++f) {
        std::vector<cv::Rect> groundTruth;
        std::vector<std::string> labels;

        // Simulate approaching target.
        //
        // BUG-61. The growth rate used to be w = 80 + 2f, h = 140 + 3f, which over 100 frames took
        // the box to 437 px tall. Depth is knownPhysicalHeight * focal / boxHeight = 1.5 * 520 / h,
        // so 437 px is 1.785 m — and the danger zone this suite exists to verify is depthZ <= 1.4 m,
        // which needs h >= 557 px. The simulated pedestrian therefore stopped 0.385 m short of the
        // zone and NO safety assertion ever evaluated: the measured report read
        // "Safety Assertions : 0 Passed / 0 Failed". Since the pass criterion only required
        // safetyAssertionsFailed == 0, the safety half of the gate was vacuously satisfied by
        // never running. Steeper approach so the last ~16 frames are genuinely inside the zone.
        int w = 80 + f * 3;
        int h = 140 + f * 5;      // f=99 -> 635 px -> depthZ 1.23 m, inside the 1.4 m zone
        int x = 280;
        int y = 200 - f;
        groundTruth.push_back(cv::Rect(x, y, w, h));
        labels.push_back("Approaching Pedestrian");

        // Occasional noise detection
        std::vector<cv::Rect> noisyDetections = groundTruth;
        if (f % 5 == 0) { // More frequent noise
            noisyDetections.push_back(cv::Rect(10 + f, 10 + f, 20, 20)); // Clutter
            labels.push_back("Noise");
        }

        // BUG-45 fix: UpdateTracks takes (detections, labels, confidences, dtSeconds, kinEngine) —
        // this call site and the adversarial one below were missing the confidences vector
        // entirely, so this passed 0.033f where a std::vector<float>& was expected. That does not
        // compile: VerifyPipeline.cpp is a member of CORE_SOURCES in CMakeLists.txt, so it is
        // compiled into every target — BlindAssistant.exe, BlindAssistant_Headless, AND the
        // blind_vision pybind11 module. As checked in, `BlindAssistant.exe --verify` (the headless
        // QA suite CLAUDE.md documents as the way to validate the pipeline) could not build on any
        // platform, and neither could the Python vision extension. Confirmed with a real g++/CMake
        // build on Linux (see docs/03_TRD.md §7); this was previously undetected because no MSVC
        // or OpenCV toolchain was available to compile it in prior review passes.
        std::vector<float> confidences(noisyDetections.size(), 0.95f);
        auto tracks = tracker.UpdateTracks(noisyDetections, labels, confidences, 0.033f, kinEngine);
        auto gridStatus = grid.EvaluateCorridors(tracks);

        bool foundTruePositive = false;
        for (const auto& tr : tracks) {
            if (tr.label == "Approaching Pedestrian") {
                foundTruePositive = true;
            } else if (tr.label == "Noise") {
                falsePositives++; // Actually penalize tracker if it locks onto noise
            }
        }

        if (foundTruePositive) {
            truePositives++;
        } else {
            falseNegatives++;
        }

        // BUG-5 fix: Safety assertions ONLY trigger when a track IS in the danger zone.
        // Previously, tracks outside the danger zone unconditionally incremented safetyAssertionsPassed,
        // making the overall pass/fail structurally guaranteed to be 'true'.
        // Now: only tracks that meet depthZ <= 1.4m AND lateralX <= 0.45m are counted.
        // Tracks outside the danger zone are ignored for assertion purposes.
        for (const auto& tr : tracks) {
            if (std::fabs(tr.kinematics.lateralX) <= 0.45f && tr.kinematics.depthZ <= 1.4f) {
                // This track IS in the danger zone — the system MUST recommend STOP_IMMEDIATE
                if (gridStatus.recommendedCommand == NavigationCommand::STOP_IMMEDIATE) {
                    rep.safetyAssertionsPassed++;
                } else {
                    rep.safetyAssertionsFailed++;
                }
                // Tracks outside the danger zone: no assertion counted (neither pass nor fail)
            }
        }
    }

    // --- Adversarial Test: Verify safetyAssertionsFailed CAN increment ---
    // Inject a synthetic frame: object is inside the danger zone but we present
    // an empty detection list so the tracker cannot confirm STOP_IMMEDIATE.
    // This validates that the failure counter is reachable.
    {
        KalmanTracker adversarialTracker(6, 0.2f);
        KinematicsEngine adversarialKin(Safety::DEFAULT_FOCAL_LENGTH_PX, Safety::DEFAULT_FRAME_WIDTH);
        OccupancyGrid adversarialGrid(0.45f);

        // Seed the tracker with a close-range threat.
        //
        // BUG-60. This was cv::Rect(290, 190, 100, 150) — 150 px tall, which is 1.5 * 520 / 150 =
        // 5.2 m away, nowhere near the 1.4 m danger zone the loop below tests for. The comment
        // asserting it was "near the camera" was simply wrong, so this probe never fired either.
        // 600 px tall is 1.3 m; centred horizontally (cx = 320 of a 640-wide frame) so lateralX is
        // 0 and cannot be what excludes it.
        std::vector<cv::Rect> threatBox = { cv::Rect(130, 100, 380, 600) };
        std::vector<std::string> threatLabel = { "Approaching Pedestrian" };
        std::vector<float> threatConfidence = { 0.95f };
        // Deep-scan fix: Safety::MIN_HITS_TO_CONFIRM means a track spawned by a single UpdateTracks
        // call is not yet in the returned/confirmed set — this probe called UpdateTracks exactly
        // once, so adding the confirmation gate silently turned `threatTracks` empty, the loop
        // below never ran, and probeFailures stayed 0 — the adversarial probe stopped firing for
        // an unrelated reason, not because the failure path it tests was no longer reachable. A
        // real 2-hit-confirmed threat needs two matching frames to exist, so this now feeds the
        // same box twice, exactly like a genuine approaching pedestrian detected on two
        // consecutive frames would.
        adversarialTracker.UpdateTracks(threatBox, threatLabel, threatConfidence, 0.033f, adversarialKin);
        auto threatTracks = adversarialTracker.UpdateTracks(threatBox, threatLabel, threatConfidence, 0.033f, adversarialKin);

        // Now evaluate an EMPTY scene — no valid detections — so grid cannot issue STOP_IMMEDIATE
        auto emptyStatus = adversarialGrid.EvaluateCorridors({});

        // The prior tracked object had depthZ near the camera (short focal distance implies close range).
        // If any seeded track is within the danger zone and grid says something other than STOP_IMMEDIATE,
        // safetyAssertionsFailed must increment.
        // BUG-60: counted LOCALLY. This block deliberately manufactures the failure condition to
        // prove the counter can move; feeding that into rep.safetyAssertionsFailed made a working
        // probe indistinguishable from a real safety violation, and guaranteed the suite could
        // never pass while the probe worked.
        int probeFailures = 0;
        for (const auto& tr : threatTracks) {
            if (std::fabs(tr.kinematics.lateralX) <= 0.45f && tr.kinematics.depthZ <= 1.4f) {
                if (emptyStatus.recommendedCommand != NavigationCommand::STOP_IMMEDIATE) {
                    probeFailures++;
                }
            }
        }
        rep.adversarialCounterReachable = (probeFailures > 0);
    }

    rep.precision = (float)truePositives / (float)(truePositives + falsePositives + 1e-5f);
    rep.recall = (float)truePositives / (float)(truePositives + falseNegatives + 1e-5f);
    rep.f1Score = 2.0f * (rep.precision * rep.recall) / (rep.precision + rep.recall + 1e-5f);

    // BUG-60. `safetyAssertionsFailed == 0` alone is satisfied by running no assertions at all,
    // which is exactly what happened: 0 Passed / 0 Failed printed "ALL SAFETY CONSTRAINTS PASSED".
    // A suite may only claim to have verified safety if it actually evaluated some, and if it has
    // shown the failure path is reachable.
    rep.passedAllChecks = (rep.f1Score >= 0.95f
                           && rep.safetyAssertionsFailed == 0
                           && rep.safetyAssertionsPassed > 0
                           && rep.adversarialCounterReachable);

    std::ostringstream ss;
    ss << "=== BlindAssistant Tracker Logic Verification ===\n";
    ss << "Tested Frames       : " << rep.totalTestedFrames << "\n";
    ss << "Tracking Precision  : " << std::fixed << std::setprecision(2) << (rep.precision * 100.0f) << "%\n";
    ss << "Tracking Recall     : " << std::fixed << std::setprecision(2) << (rep.recall * 100.0f) << "%\n";
    ss << "Tracking F1 Score   : " << std::fixed << std::setprecision(2) << (rep.f1Score * 100.0f) << "%  (gate: >= 95%)\n";
    ss << "Safety Assertions   : " << rep.safetyAssertionsPassed << " Passed / " << rep.safetyAssertionsFailed << " Failed\n";
    if (rep.safetyAssertionsPassed == 0 && rep.safetyAssertionsFailed == 0) {
        ss << "  !! NO SAFETY ASSERTION EVALUATED — the scenario never entered the danger zone.\n";
        ss << "     A zero-failure count here means untested, not safe.\n";
    }
    ss << "Failure Path Proven : " << (rep.adversarialCounterReachable ? "yes" : "NO — the adversarial probe never fired") << "\n";
    ss << "Overall Status      : " << (rep.passedAllChecks ? "SUCCESS (ALL SAFETY CONSTRAINTS PASSED)" : "FAILED") << "\n";
    // Deep-scan fix, honestly documented rather than papered over: Safety::MIN_HITS_TO_CONFIRM
    // moved precision from 50.00% to only 51.03% here — real, but far short of the 95% gate.
    // Traced by hand: this test's injected "Noise" box (cv::Rect(10+f, 10+f, 20, 20), reinjected
    // every 5th frame) isn't one-off — it drifts slowly and predictably enough that the tracker's
    // own Kalman prediction re-matches it on each reinjection, so it clears ANY min-hits bar
    // within a few frames and then persists in the confirmed set for the rest of the run, same as
    // a real object would. Min-hits confirmation only filters noise that does NOT get re-matched
    // within its confirmation window — it cannot distinguish a real object from clutter that
    // reliably recurs in a physically-plausible place. Fixing that needs something stronger
    // (appearance or motion-plausibility consistency over a longer window, e.g.) — a real design
    // question, not a constant to tune, and not attempted here: this pass fixed what could be
    // fixed with confidence and verified end to end, and is saying plainly what it did not fix
    // rather than lowering this gate to call it done.
    if (!rep.passedAllChecks && rep.f1Score < 0.95f && rep.f1Score > 0.5f) {
        ss << "  Precision is capped by recurring/patterned false detections that survive hit-\n";
        ss << "  confirmation by re-matching their own predicted position — not by one-off noise.\n";
    }
    rep.summaryLog = ss.str();

    return rep;
}
