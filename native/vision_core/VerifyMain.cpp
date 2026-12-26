// VerifyMain.cpp - Standalone headless CLI runner for VerifyPipeline QA checks.
// BlindAssistant VC++ - Assistive Vision & Navigation Platform

#include "VerifyPipeline.h"
#include <iostream>

int main() {
    const auto report = VerifyPipeline::RunComprehensiveQA();
    std::cout << report.summaryLog << std::endl;
    return report.passedAllChecks ? 0 : 1;
}
