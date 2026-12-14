// KinematicsEngine.cpp - Monocular 3D Kinematics Implementation
// BlindAssistant VC++ - Assistive Vision & Navigation Platform

#include "KinematicsEngine.h"
#include <cctype>
#include <cmath>
#include <algorithm>
#include <sstream>
#include <iomanip>

namespace {
    std::string NormalizeLabel(const std::string& label) {
        std::string out;
        out.reserve(label.size());
        for (char c : label) {
            out.push_back(static_cast<char>(std::tolower(static_cast<unsigned char>(c))));
        }
        size_t first = out.find_first_not_of(" \t\r\n");
        if (first == std::string::npos) return "";
        size_t last = out.find_last_not_of(" \t\r\n");
        return out.substr(first, last - first + 1);
    }

    bool IsAsciiWordChar(unsigned char c) {
        return std::isalnum(c) || c == '-';
    }
}

KinematicsEngine::KinematicsEngine(float focalLengthPx, float frameWidth)
    : m_focalLengthXPx((std::max)(1.0f, focalLengthPx)),
      m_focalLengthYPx((std::max)(1.0f, focalLengthPx)),
      m_frameCenterXPx((std::max)(1.0f, frameWidth) * 0.5f),
      m_frameWidth((std::max)(1.0f, frameWidth)),
      m_hasRealIntrinsics(false) {
}

void KinematicsEngine::SetIntrinsics(float focalLengthPx, float frameWidth) {
    SetIntrinsics(focalLengthPx, focalLengthPx, frameWidth * 0.5f, frameWidth);
}

void KinematicsEngine::SetIntrinsics(float fx, float fy, float cx, float frameWidth) {
    if (fx <= 0.0f || fy <= 0.0f) return;
    m_focalLengthXPx = fx;
    m_focalLengthYPx = fy;
    m_frameWidth = (std::max)(1.0f, frameWidth);
    m_frameCenterXPx = (cx > 0.0f) ? cx : (m_frameWidth * 0.5f);
    m_hasRealIntrinsics = true;
}

void KinematicsEngine::SetFrameWidth(float frameWidth) {
    m_frameWidth = (std::max)(1.0f, frameWidth);
    if (!m_hasRealIntrinsics) {
        m_frameCenterXPx = m_frameWidth * 0.5f;
    }
}

Safety::PhysicalPrior KinematicsEngine::LookupPhysicalPrior(const std::string& label) {
    std::string norm = NormalizeLabel(label);
    if (norm.empty()) {
        return { Safety::DEFAULT_UNKNOWN_HEIGHT_M, 0.0f, false };
    }

    // 1. Exact alias lookup matching safety_contract.py
    for (int i = 0; i < Safety::EXACT_PRIOR_COUNT; ++i) {
        if (norm == Safety::EXACT_PRIORS[i].key) {
            return Safety::EXACT_PRIORS[i].prior;
        }
    }

    // 2. Known COCO class not in EXACT_PRIORS (e.g. "carrot", "hot dog", "toothbrush"):
    // return untrusted default immediately so substring collisions cannot fire.
    for (int i = 0; i < Safety::COCO_CLASS_COUNT; ++i) {
        if (norm == Safety::COCO_CLASS_NAMES[i]) {
            return { Safety::DEFAULT_UNKNOWN_HEIGHT_M, 0.0f, false };
        }
    }

    // 3. Free-form descriptive label (e.g. "parked car", "delivery truck"): match whole words.
    size_t i = 0;
    while (i < norm.size()) {
        while (i < norm.size() && !IsAsciiWordChar(static_cast<unsigned char>(norm[i]))) ++i;
        size_t start = i;
        while (i < norm.size() && IsAsciiWordChar(static_cast<unsigned char>(norm[i]))) ++i;
        if (i > start) {
            std::string tok = norm.substr(start, i - start);
            for (int k = 0; k < Safety::TOKEN_PRIOR_COUNT; ++k) {
                if (tok == Safety::TOKEN_PRIORS[k].key) {
                    return Safety::TOKEN_PRIORS[k].prior;
                }
            }
        }
    }

    return { Safety::DEFAULT_UNKNOWN_HEIGHT_M, 0.0f, false };
}

bool KinematicsEngine::IsHeightKnown(const std::string& label) {
    return LookupPhysicalPrior(label).heightKnown;
}

KinematicState KinematicsEngine::EstimateMonocularHeuristicKinematics(const cv::Rect& currBox, const cv::Rect& prevBox,
                                                                      float dtSeconds, const std::string& label) {
    KinematicState state;
    const Safety::PhysicalPrior prior = LookupPhysicalPrior(label);
    const float knownPhysicalHeightMeters = prior.heightMeters;

    float currBoxH = (std::max)(1.0f, (float)currBox.height);
    state.depthZ = (knownPhysicalHeightMeters * m_focalLengthYPx) / currBoxH;

    float boxCenterX = currBox.x + currBox.width * 0.5f;
    float offsetXPx = boxCenterX - m_frameCenterXPx;
    state.lateralX = (offsetXPx * state.depthZ) / m_focalLengthXPx;

    if (dtSeconds > 0.001f && prevBox.width > 0 && prevBox.height > 0) {
        float prevBoxH = (std::max)(1.0f, (float)prevBox.height);
        float prevDepthZ = (knownPhysicalHeightMeters * m_focalLengthYPx) / prevBoxH;
        float prevBoxCenterX = prevBox.x + prevBox.width * 0.5f;
        float prevLateralX = ((prevBoxCenterX - m_frameCenterXPx) * prevDepthZ) / m_focalLengthXPx;

        float vz = (state.depthZ - prevDepthZ) / dtSeconds;
        float vx = (state.lateralX - prevLateralX) / dtSeconds;
        state.velocityZ = std::clamp(vz, -Safety::MAX_SPEED_CAP_MPS, Safety::MAX_SPEED_CAP_MPS);
        state.velocityX = std::clamp(vx, -Safety::MAX_SPEED_CAP_MPS, Safety::MAX_SPEED_CAP_MPS);
    } else {
        state.velocityZ = 0.0f;
        state.velocityX = 0.0f;
    }

    if (prior.heightKnown && state.velocityZ < -0.15f && state.depthZ > 0.1f) {
        state.timeToCollision = state.depthZ / std::fabs(state.velocityZ);
        state.isCollisionHazard = (state.timeToCollision <= 2.5f && std::fabs(state.lateralX) <= 0.65f);
    } else {
        state.timeToCollision = 99.9f;
        state.isCollisionHazard = false;
    }

    return state;
}

std::string KinematicsEngine::FormatTTC(float ttc) {
    if (ttc >= 90.0f) return "Safe";
    std::ostringstream ss;
    ss << std::fixed << std::setprecision(1) << ttc << "s";
    return ss.str();
}

float KinematicsEngine::EstimateDynamicMass(const std::string& label) {
    return LookupPhysicalPrior(label).massKg;
}
