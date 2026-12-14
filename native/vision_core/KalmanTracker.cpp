// KalmanTracker.cpp - 7-State Linear Kalman Filter & Tracking Implementation
// Feature 36: Deep-Sort ID Persistence (IoU + aspect-ratio Kalman tracker proxy)
// BlindAssistant VC++ - Assistive Vision & Navigation Platform

#include "KalmanTracker.h"
#include <algorithm>
#include <cmath>

KalmanTracker::KalmanTracker(int maxMissedFrames, float iouThreshold, int minHitsToConfirm)
    : m_nextTrackId(101), m_maxMissedFrames(maxMissedFrames), m_iouThreshold(iouThreshold),
      m_minHitsToConfirm(minHitsToConfirm) {
}

float KalmanTracker::CalculateIoU(const cv::Rect& a, const cv::Rect& b) {
    cv::Rect intersection = a & b;
    float interArea = (float)(intersection.width * intersection.height);
    float unionArea = (float)(a.width * a.height + b.width * b.height) - interArea;
    return (unionArea <= 0.0001f) ? 0.0f : (interArea / unionArea);
}

ThreatLevel KalmanTracker::EvaluateThreat(const KinematicState& kin, const cv::Rect& box, int frameWidth, bool depthTrustworthy) {
    (void)box;
    (void)frameWidth;
    if (!depthTrustworthy) {
        return (std::fabs(kin.lateralX) <= Safety::MEDIUM_LATERAL_M) ? ThreatLevel::MEDIUM : ThreatLevel::LOW;
    }
    if (kin.timeToCollision <= Safety::CRITICAL_TTC_S && std::fabs(kin.lateralX) <= Safety::CRITICAL_LATERAL_M) {
        return ThreatLevel::CRITICAL;
    }
    if (kin.timeToCollision <= Safety::HIGH_TTC_S && std::fabs(kin.lateralX) <= Safety::HIGH_LATERAL_M) {
        return ThreatLevel::HIGH;
    }
    if (kin.depthZ <= Safety::MEDIUM_DEPTH_M && std::fabs(kin.lateralX) <= Safety::MEDIUM_LATERAL_M) {
        return ThreatLevel::MEDIUM;
    }
    return ThreatLevel::LOW;
}

cv::KalmanFilter KalmanTracker::CreateKalmanFilter7(const cv::Rect& initBox) {
    // 7 state variables: [x, y, area, aspect_ratio, vx, vy, v_area]
    cv::KalmanFilter kf(7, 4, 0, CV_32F);
    cv::setIdentity(kf.transitionMatrix);
    kf.transitionMatrix.at<float>(0, 4) = 1.0f;
    kf.transitionMatrix.at<float>(1, 5) = 1.0f;
    kf.transitionMatrix.at<float>(2, 6) = 1.0f;

    kf.measurementMatrix = cv::Mat::zeros(4, 7, CV_32F);
    kf.measurementMatrix.at<float>(0, 0) = 1.0f;
    kf.measurementMatrix.at<float>(1, 1) = 1.0f;
    kf.measurementMatrix.at<float>(2, 2) = 1.0f;
    kf.measurementMatrix.at<float>(3, 3) = 1.0f;

    cv::setIdentity(kf.processNoiseCov, cv::Scalar::all(1e-2));
    cv::setIdentity(kf.measurementNoiseCov, cv::Scalar::all(1e-1));
    cv::setIdentity(kf.errorCovPost, cv::Scalar::all(1.0f));

    float cx = initBox.x + initBox.width * 0.5f;
    float cy = initBox.y + initBox.height * 0.5f;
    float area = (float)(initBox.width * initBox.height);
    float aspect = (float)initBox.width / (float)(std::max)(1, initBox.height);

    kf.statePost.at<float>(0) = cx;
    kf.statePost.at<float>(1) = cy;
    kf.statePost.at<float>(2) = area;
    kf.statePost.at<float>(3) = aspect;
    kf.statePost.at<float>(4) = 0.0f;
    kf.statePost.at<float>(5) = 0.0f;
    kf.statePost.at<float>(6) = 0.0f;

    return kf;
}

cv::Rect KalmanTracker::PredictKalmanBox(TrackedObstacle& obs) {
    cv::Mat pred = obs.kf.predict();
    float cx = pred.at<float>(0);
    float cy = pred.at<float>(1);
    float area = (std::max)(100.0f, pred.at<float>(2));
    float aspect = (std::max)(0.1f, pred.at<float>(3));

    float h = std::sqrt(area / aspect);
    float w = aspect * h;

    int bx = (int)(cx - w * 0.5f);
    int by = (int)(cy - h * 0.5f);
    return cv::Rect(bx, by, (int)w, (int)h);
}

void KalmanTracker::CorrectKalmanBox(TrackedObstacle& obs, const cv::Rect& measBox) {
    cv::Mat meas(4, 1, CV_32F);
    meas.at<float>(0) = measBox.x + measBox.width * 0.5f;
    meas.at<float>(1) = measBox.y + measBox.height * 0.5f;
    meas.at<float>(2) = (float)(measBox.width * measBox.height);
    meas.at<float>(3) = (float)measBox.width / (float)(std::max)(1, measBox.height);

    obs.kf.correct(meas);
    
    // SC-07: Use Kalman-corrected state instead of raw measurement for smoother tracking
    cv::Mat estimated = obs.kf.statePost;
    float cx = estimated.at<float>(0);
    float cy = estimated.at<float>(1);
    float area = (std::max)(100.0f, estimated.at<float>(2));
    float aspect = (std::max)(0.1f, estimated.at<float>(3));

    float h = std::sqrt(area / aspect);
    float w = aspect * h;

    obs.bbox = cv::Rect((int)(cx - w * 0.5f), (int)(cy - h * 0.5f), (int)w, (int)h);
}

std::vector<TrackedObstacle> KalmanTracker::UpdateTracks(const std::vector<cv::Rect>& detections,
                                                         const std::vector<std::string>& labels,
                                                         const std::vector<float>& confidences,
                                                         float dtSeconds,
                                                         KinematicsEngine& kinEngine) {
    size_t numTracks = m_activeTracks.size();
    size_t numDets = detections.size();
    const float frameW = (float)(std::max)(1, kinEngine.GetFrameWidth());
    const float clampedDt = std::clamp(dtSeconds, 0.005f, 0.5f);

    // Step 1: Predict all active Kalman filter states (preserving confirmed prior box in lastConfirmedBbox)
    std::vector<cv::Rect> priorBoxes(numTracks);
    for (size_t t = 0; t < numTracks; ++t) {
        priorBoxes[t] = m_activeTracks[t].bbox;
        m_activeTracks[t].prevBbox = priorBoxes[t];
        m_activeTracks[t].kf.transitionMatrix.at<float>(0, 4) = clampedDt;
        m_activeTracks[t].kf.transitionMatrix.at<float>(1, 5) = clampedDt;
        m_activeTracks[t].kf.transitionMatrix.at<float>(2, 6) = clampedDt;
        m_activeTracks[t].bbox = PredictKalmanBox(m_activeTracks[t]);
    }

    // Step 2: Build IoU Cost Matrix & Optimal Assignment (Strict Weak Ordering)
    std::vector<bool> detAssigned(numDets, false);
    std::vector<bool> trackAssigned(numTracks, false);

    struct MatchPair { int t; int d; float iou; float appearanceDist; float score; };
    std::vector<MatchPair> possibleMatches;
    for (size_t t = 0; t < numTracks; ++t) {
        for (size_t d = 0; d < numDets; ++d) {
            const std::string detLabel = (d < labels.size()) ? labels[d] : "";
            const bool sameClass = (m_activeTracks[t].label == detLabel);
            float iou = CalculateIoU(m_activeTracks[t].bbox, detections[d]);
            if (!sameClass && iou < 0.55f) {
                continue;
            }

            float aspectT = (float)m_activeTracks[t].bbox.height / (float)std::max(1, m_activeTracks[t].bbox.width);
            float aspectD = (float)detections[d].height / (float)std::max(1, detections[d].width);
            float appearanceDist = std::fabs(aspectT - aspectD);

            float tCx = m_activeTracks[t].bbox.x + m_activeTracks[t].bbox.width * 0.5f;
            float tCy = m_activeTracks[t].bbox.y + m_activeTracks[t].bbox.height * 0.5f;
            float dCx = detections[d].x + detections[d].width * 0.5f;
            float dCy = detections[d].y + detections[d].height * 0.5f;
            float centerDistPx = std::hypot(dCx - tCx, dCy - tCy);

            if (iou > m_iouThreshold ||
                (sameClass && appearanceDist < 0.15f && m_activeTracks[t].missedFrames > 0 && centerDistPx < frameW * 0.25f)) {
                float score = iou - 0.10f * appearanceDist;
                possibleMatches.push_back({(int)t, (int)d, iou, appearanceDist, score});
            }
        }
    }

    std::sort(possibleMatches.begin(), possibleMatches.end(), [](const MatchPair& a, const MatchPair& b) {
        if (a.score != b.score) return a.score > b.score;
        if (a.t != b.t) return a.t < b.t;
        return a.d < b.d;
    });

    for (const auto& match : possibleMatches) {
        if (!trackAssigned[match.t] && !detAssigned[match.d]) {
            trackAssigned[match.t] = true;
            detAssigned[match.d] = true;
            m_activeTracks[match.t].prevBbox = priorBoxes[match.t];
            CorrectKalmanBox(m_activeTracks[match.t], detections[match.d]);
            if (match.d < (int)labels.size()) {
                m_activeTracks[match.t].label = labels[match.d];
            }
            if (match.d < (int)confidences.size()) {
                m_activeTracks[match.t].confidence = confidences[match.d];
            }
            m_activeTracks[match.t].missedFrames = 0;
            m_activeTracks[match.t].totalTrackedFrames++;
        }
    }

    for (size_t t = 0; t < numTracks; ++t) {
        if (!trackAssigned[t]) {
            m_activeTracks[t].missedFrames++;
        }
    }

    // Step 3: Spawn new tracks for unassigned detections
    for (size_t d = 0; d < numDets; ++d) {
        if (!detAssigned[d]) {
            TrackedObstacle obs;
            obs.id = m_nextTrackId++;
            obs.label = (d < labels.size()) ? labels[d] : "Unknown Moving Obstacle";
            obs.confidence = (d < confidences.size()) ? confidences[d] : 0.95f;
            obs.bbox = detections[d];
            obs.prevBbox = detections[d];
            obs.missedFrames = 0;
            obs.totalTrackedFrames = 1;
            obs.kf = CreateKalmanFilter7(detections[d]);

            int colorSeed = obs.id * 73;
            obs.color = cv::Scalar(40 + (colorSeed % 180), 80 + ((colorSeed / 3) % 160), 200);

            m_activeTracks.push_back(obs);
        }
    }

    // Step 4: Prune stale/lost tracks & update kinematics with real intrinsics & clamped dt
    std::vector<TrackedObstacle> updated;
    const int widthInt = kinEngine.GetFrameWidth();
    for (auto& tr : m_activeTracks) {
        if (tr.missedFrames <= m_maxMissedFrames) {
            if (tr.missedFrames == 0) {
                tr.kinematics = kinEngine.EstimateMonocularHeuristicKinematics(tr.bbox, tr.prevBbox, clampedDt, tr.label);
                tr.threatLevel = EvaluateThreat(tr.kinematics, tr.bbox, widthInt, KinematicsEngine::IsHeightKnown(tr.label));
            }
            updated.push_back(tr);
        }
    }
    m_activeTracks = updated;

    // Emit only confirmed, currently-observed tracks (no coasting ghost alerts)
    std::vector<TrackedObstacle> confirmed;
    for (const auto& tr : m_activeTracks) {
        if (tr.totalTrackedFrames >= m_minHitsToConfirm && tr.missedFrames == 0) {
            confirmed.push_back(tr);
        }
    }
    return confirmed;
}
