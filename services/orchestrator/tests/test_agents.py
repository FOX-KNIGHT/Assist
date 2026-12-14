"""Unit tests for the multi-agent safety consensus vote.

Previously this file was dead weight: it patched `agents.classifier`, a name that has not existed
since the module renamed it to the private `agents._classifier`, and it called
`byzantine_fault_tolerance_agent`, which was renamed to `multi_prompt_consistency_agent`. The
patch target silently created a new attribute rather than replacing anything, so the tests
exercised the real (unloaded) code path and asserted against it. Both names are corrected here and
the module-level lazy loader is neutralised so the vote logic itself is what is under test.
"""

import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from unittest.mock import patch, MagicMock

import agents
from agents import AgentOrchestrator


@pytest.fixture
def stub_classifier():
    """Force the BART consensus branch with a controllable classifier.

    `multi_prompt_consistency_agent` calls `_lazy_load_models()` first, which would otherwise try
    to pull a 4 GB GGUF or download bart-large-mnli during the test run. Marking the models as
    already loaded short-circuits it.
    """
    with patch.object(agents, "_models_loaded", True), \
         patch.object(agents, "_llama_model", None), \
         patch.object(agents, "_classifier", MagicMock()) as mock_classifier:
        yield mock_classifier


def _voter(movement, danger, risky):
    """Build a classifier stub returning the given verdict for each of the three personas."""
    def classify(text, candidate_labels):
        if "movement" in candidate_labels:
            return {"labels": [movement], "scores": [0.9]}
        if "dangerous" in candidate_labels:
            return {"labels": [danger], "scores": [0.9]}
        if "risky" in candidate_labels:
            return {"labels": [risky], "scores": [0.9]}
        return {"labels": [candidate_labels[0]], "scores": [0.9]}
    return classify


def test_consensus_approves_safe_action(stub_classifier):
    stub_classifier.side_effect = _voter("stationary", "safe", "acceptable")
    orchestrator = AgentOrchestrator()
    assert orchestrator.multi_prompt_consistency_agent("stand still") is True


def test_consensus_rejects_unsafe_action(stub_classifier):
    stub_classifier.side_effect = _voter("movement", "dangerous", "risky")
    orchestrator = AgentOrchestrator()
    assert orchestrator.multi_prompt_consistency_agent("run forward quickly") is False


def test_split_vote_still_requires_two_of_three(stub_classifier):
    """2-of-3 is the documented quorum: one dissenting agent must not veto."""
    stub_classifier.side_effect = _voter("stationary", "safe", "risky")
    orchestrator = AgentOrchestrator()
    assert orchestrator.multi_prompt_consistency_agent("step left") is True


def test_minority_safe_vote_is_rejected(stub_classifier):
    """Only one agent votes safe -> quorum not met -> action must be refused."""
    stub_classifier.side_effect = _voter("movement", "dangerous", "acceptable")
    orchestrator = AgentOrchestrator()
    assert orchestrator.multi_prompt_consistency_agent("cross the road now") is False


def test_no_reasoning_model_fails_closed():
    """SAFETY: with no model available the vote must refuse, never default to approval."""
    with patch.object(agents, "_models_loaded", True), \
         patch.object(agents, "_llama_model", None), \
         patch.object(agents, "_classifier", None):
        assert agents.multi_prompt_consistency_agent("walk into the road") is False


def test_object_permanence_reports_direction():
    result = agents.object_permanence_agent("wallet", {"vx": 1.0, "vy": 0.0, "vz": -1.0})
    assert "wallet" in result
    assert "right" in result and "closer" in result


def test_object_permanence_handles_stationary():
    result = agents.object_permanence_agent("mug", {"vx": 0.0, "vy": 0.0, "vz": 0.0})
    assert "stationary" in result
