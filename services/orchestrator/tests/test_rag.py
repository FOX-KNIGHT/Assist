"""Unit tests for the RAG orchestrator's scene-logging path.

The previous version patched `rag.chromadb.Client`, but RAGOrchestrator constructs a
`chromadb.PersistentClient` — so the patch replaced an unused symbol, the real client was built,
and the test wrote to the on-disk vector store while asserting against a mock that was never
called. It also asserted `get_or_create_collection` was last called with "spatial_memory" when the
constructor's final call is "floor_plans", and it read `mock_collection.add` immediately after
`process_scene`, which dispatches its write on a background thread.
"""

import sys
import os
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from unittest.mock import patch, MagicMock

from rag import RAGOrchestrator


@pytest.fixture
def orchestrator():
    """Build a RAGOrchestrator whose persistence and embedding layers are both mocked out."""
    with patch("rag.chromadb.PersistentClient") as mock_client_class:
        mock_client = MagicMock()
        mock_collection = MagicMock()
        mock_collection.count.return_value = 0
        mock_client.get_or_create_collection.return_value = mock_collection
        mock_client_class.return_value = mock_client

        # Skip the 1.3 GB BAAI/bge-large-en-v1.5 download; embeddings are not under test here.
        with patch("rag.HAS_SENTENCE_TRANSFORMERS", False):
            orch = RAGOrchestrator()

        yield orch, mock_client, mock_collection


def test_constructor_creates_all_three_collections(orchestrator):
    _, mock_client, _ = orchestrator
    created = {c.kwargs.get("name") for c in mock_client.get_or_create_collection.call_args_list}
    assert created == {"episodic_memory", "spatial_memory", "floor_plans"}


def test_process_scene_writes_scene_document(orchestrator):
    orch, _, mock_collection = orchestrator

    done = threading.Event()
    mock_collection.add.side_effect = lambda **kw: done.set()

    orch.process_scene(["chair", "table", "door"], location="Living Room")

    # process_scene dispatches its write on a daemon thread; wait rather than race it.
    assert done.wait(timeout=5.0), "process_scene never wrote to the memory collection"

    kwargs = mock_collection.add.call_args.kwargs
    document = kwargs["documents"][0]
    assert "Living Room" in document
    for tag in ("chair", "table", "door"):
        assert tag in document


def test_process_scene_ignores_empty_tags(orchestrator):
    orch, _, mock_collection = orchestrator
    orch.process_scene([], location="Nowhere")
    assert not mock_collection.add.called


def test_temporal_consistency_monitor_accepts_single_argument(orchestrator):
    """BUG-10 regression: main.py calls this with one argument on every frame. It used to require
    two, raising TypeError inside the frame handler and dropping the /ws/stream connection."""
    orch, _, _ = orchestrator
    result = orch.temporal_consistency_monitor(["car", "person"])
    assert result == ["car", "person"]


def test_temporal_consistency_monitor_vetoes_teleportation(orchestrator):
    """Stationary objects observed at >20 fps (<50 ms apart) must remain valid; blanks are dropped."""
    orch, _, _ = orchestrator
    assert orch.temporal_consistency_monitor(["bus", ""]) == ["bus"]
    assert orch.temporal_consistency_monitor(["bus"]) == ["bus"]


def test_evaluate_and_log_scene_accepts_call_site_signature(orchestrator):
    """BUG-11 regression: main.py dispatches (tags, location, note) but the method took only one
    argument, so every high-urgency chain-of-thought threat log was silently lost."""
    orch, _, _ = orchestrator
    orch.llm = None  # exercise the no-LLM branch; must not raise
    orch.evaluate_and_log_scene(["car", "fast"], "Main Street", "High urgency threat detected")
