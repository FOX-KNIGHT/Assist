"""Regression tests for the safety-critical defects found in the deep audit.

Each test here corresponds to a specific bug that was reachable in production and that no existing
test would have caught. They are deliberately narrow: they pin the contract, not the implementation.
"""

import sys
import os
import inspect

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest


def _strip_comments(src: str, marker: str) -> str:
    """Return only the executable lines, so assertions about source content are not satisfied (or
    defeated) by prose in the surrounding explanatory comments."""
    out = []
    for line in src.splitlines():
        stripped = line.strip()
        if stripped.startswith(marker):
            continue
        out.append(line)
    return "\n".join(out)


# ============================================================
# BUG-9: TTSMixer.play_spatial_audio did not exist
# ============================================================

def test_tts_mixer_exposes_play_spatial_audio():
    """main.py calls tts_mixer.play_spatial_audio() from seven places, including the SOS dispatch
    endpoint and the Rust local-SOS fallback. The method was never defined, so every one of those
    calls raised AttributeError. In /api/emergency_dispatch the call sits *above* the Twilio block,
    which meant the emergency SMS was never sent — the single most severe defect in the system."""
    pytest.importorskip("pyttsx3")
    from audio import TTSMixer
    assert hasattr(TTSMixer, "play_spatial_audio"), (
        "TTSMixer.play_spatial_audio is missing; every SOS path in main.py raises AttributeError."
    )
    sig = inspect.signature(TTSMixer.play_spatial_audio)
    # Must accept a single positional message, as all seven call sites invoke it that way.
    params = [p for name, p in sig.parameters.items() if name != "self"]
    assert params and params[0].name == "text"


def test_play_spatial_audio_never_raises_on_empty_input():
    """Emergency paths must not be able to fail on a degenerate message."""
    pytest.importorskip("pyttsx3")
    from audio import TTSMixer
    mixer = TTSMixer()
    assert mixer.play_spatial_audio("") is False


# ============================================================
# BUG-19 / BUG-20: routing graph reachability and node naming
# ============================================================

def test_default_destination_is_reachable_from_every_room():
    """main.py routes to 'front_door' by default on every frame. With the original one-way DiGraph
    that destination was unreachable from all nine nodes."""
    pytest.importorskip("networkx")
    from routing import RoutingEngine
    engine = RoutingEngine()
    for node in list(engine.graph.nodes()):
        result = engine.get_route(node, "front_door", objective="SAFEST")
        assert "No valid path" not in result, f"front_door unreachable from {node}: {result}"


def test_node_name_normalisation_handles_spaces_and_case():
    pytest.importorskip("networkx")
    from routing import RoutingEngine
    assert RoutingEngine._normalize_node("Living Room") == "living_room"
    assert RoutingEngine._normalize_node("  FRONT-DOOR ") == "front_door"


# ============================================================
# BUG-10 / BUG-11: RAG call-site arity
# ============================================================

def test_rag_methods_match_their_call_sites():
    """Both methods are invoked from main.py with argument counts their signatures rejected."""
    pytest.importorskip("chromadb")
    from rag import RAGOrchestrator

    tcm = inspect.signature(RAGOrchestrator.temporal_consistency_monitor)
    required = [
        n for n, p in tcm.parameters.items()
        if n != "self" and p.default is inspect.Parameter.empty
    ]
    assert required == ["current_tags"], (
        "temporal_consistency_monitor must be callable with one argument; main.py does exactly that."
    )

    els = inspect.signature(RAGOrchestrator.evaluate_and_log_scene)
    assert len([n for n in els.parameters if n != "self"]) >= 3, (
        "evaluate_and_log_scene is dispatched with (tags, location, note) from main.py."
    )


# ============================================================
# BUG-22: Julia mass sentinel collision
# ============================================================

def test_julia_bridge_only_treats_zero_as_unknown_mass():
    """C++ EstimateDynamicMass returns exactly 1500.0 for a car. The bridge used to treat that real
    value as a sentinel meaning 'unknown', discarding it and re-deriving ~3240 kg from bbox volume —
    more than doubling the lethality index for the most common road hazard."""
    bridge = os.path.join(os.path.dirname(__file__), "..", "..", "..", "services", "julia_physics", "bridge.jl")
    src = _strip_comments(open(bridge, encoding="utf-8").read(), "#")
    assert "mass == 1500.0" not in src, "1500.0 is a real car mass, not an unknown-mass sentinel."
    assert "mass <= 0.0" in src


# ============================================================
# BUG-31: YOLO class labels
# ============================================================

def test_cpp_vision_preserves_yolo_class_labels():
    """Every YOLO detection used to be labelled the literal string 'YOLO Threat', so Python's
    vehicle/chair label matching and the C++ semantic height table were all unreachable."""
    engine = os.path.join(os.path.dirname(__file__), "..", "..", "..", "native", "vision_core", "HybridVisionEngine.cpp")
    src = _strip_comments(open(engine, encoding="utf-8").read(), "//")
    assert "Safety::COCO_CLASS_NAMES" in src, "COCO class names must survive the YOLO decode."
    assert '"YOLO Threat"' not in src, "Detections must carry their predicted class, not a placeholder."
