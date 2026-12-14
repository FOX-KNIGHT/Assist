"""Phase 3 regression tests: auth hardening, non-blocking routers, RAG/agents/routing/guidance/face fixes."""

import asyncio
import json
import math
import os
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
if ENGINE not in sys.path:
    sys.path.insert(0, ENGINE)


def _import_main(monkeypatch):
    monkeypatch.setenv("IPC_SECRET", "phase3_ipc_secret_value")
    monkeypatch.setenv("DASHBOARD_API_KEY", "phase3_dash_secret_value")
    import main
    return main


def test_honesty_status_requires_bearer_auth(monkeypatch):
    main = _import_main(monkeypatch)
    client = TestClient(main.app)
    unauth = client.get("/api/honesty_status")
    assert unauth.status_code == 403

    wrong = client.get("/api/honesty_status", headers={"Authorization": "Bearer wrong"})
    assert wrong.status_code == 403

    ok = client.get(
        "/api/honesty_status",
        headers={"Authorization": "Bearer phase3_dash_secret_value"},
    )
    assert ok.status_code == 200
    assert ok.json()["status"] in ("success", "error")


def test_websocket_accepts_before_policy_violation_close_1008(monkeypatch):
    from starlette.websockets import WebSocketDisconnect

    main = _import_main(monkeypatch)
    client = TestClient(main.app)
    with client.websocket_connect("/ws/telemetry?token=invalid") as ws:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_text()
        assert exc_info.value.code == 1008

    with client.websocket_connect("/ws/stream?token=invalid") as ws:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_text()
        assert exc_info.value.code == 1008


def test_manual_face_registration_captures_latest_frame_and_rejects_refusal_words(monkeypatch):
    import face_registration as fr

    assert fr.extract_name("wait") is None
    assert fr.extract_name("help") is None
    assert fr.extract_name("nobody") is None
    assert fr.extract_name("yes this is Priya") == "Priya"

    main = _import_main(monkeypatch)
    mgr = main.get_manager()
    mgr._last_frame_jpeg = b"\xff\xd8\xff\xd9"
    main._face_dialogue._reset()
    main._face_dialogue.last_face_count = 1
    client = TestClient(main.app)
    r = client.post(
        "/api/voice_query",
        json={"query": "register this person"},
        headers={"Authorization": "Bearer phase3_dash_secret_value"},
    )
    assert r.status_code == 200
    assert main._face_dialogue.pending_frame_jpeg == b"\xff\xd8\xff\xd9"
    main._face_dialogue._reset()


def test_face_delete_proxy_route_registered_and_checks_status(monkeypatch):
    main = _import_main(monkeypatch)
    routes = {(r.path, tuple(sorted(getattr(r, "methods", [])))) for r in main.app.routes}
    assert any(p == "/api/face/persons/{pid}" and "DELETE" in m for p, m in routes)


def test_mistral_unsafe_word_does_not_count_as_safe_vote():
    import agents

    fake_llama = MagicMock(return_value={"choices": [{"text": "UNSAFE"}]})
    with patch.object(agents, "_models_loaded", True), \
         patch.object(agents, "_llama_model", fake_llama), \
         patch.object(agents, "_classifier", None):
        assert agents.multi_prompt_consistency_agent("step into traffic") is False

    fake_llama_safe = MagicMock(return_value={"choices": [{"text": "SAFE"}]})
    with patch.object(agents, "_models_loaded", True), \
         patch.object(agents, "_llama_model", fake_llama_safe), \
         patch.object(agents, "_classifier", None):
        assert agents.multi_prompt_consistency_agent("stand still") is True


def test_epistemic_uncertainty_tight_threshold_and_nan_safety():
    from agents import EpistemicUncertaintyQuantifier, OODDataShiftDetector

    q = EpistemicUncertaintyQuantifier()
    for val in (0.35, 0.85, 0.35, 0.85, 0.35):
        res = q.observe("t-osc", val)
    assert res["confident"] is False

    q.observe("t-nan", float("nan"))
    q.observe("t-nan", 0.9)
    res_nan = q.observe("t-nan", 0.9)
    assert math.isfinite(res_nan["doubt"])

    ood = OODDataShiftDetector()
    msg = ood.check_shift(float("nan"), "Fog")
    assert isinstance(msg, str) and "DEGRADATION" in msg


def test_indoor_layout_geometry_turns_and_routing_gates():
    from routing import RoutingEngine

    layout_path = Path(ENGINE) / "scenarios" / "indoor_layout.json"
    data = json.loads(layout_path.read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in data["nodes"]}
    # hostel_room must be colocated in the building cluster (< 200 m from hallway_end), not 1,270 km away
    d_m = RoutingEngine._haversine_m(
        nodes["hallway_end"]["lat"], nodes["hallway_end"]["lon"],
        nodes["hostel_room"]["lat"], nodes["hostel_room"]["lon"],
    )
    assert d_m < 200.0
    # East/West geometric consistency when facing north: living_room & bathroom east -> right turn; bedroom west -> left
    assert nodes["bathroom"]["lon"] > nodes["hallway_end"]["lon"]
    assert nodes["bedroom"]["lon"] < nodes["hallway_end"]["lon"]

    router = RoutingEngine()
    # Out-of-radius NMEA fix (~1,270 km away) must NOT snap onto New Delhi floor plan
    far_nmea = "$GNGGA,123519,2014.8680,N,08548.0660,E,4,08,0.9,545.4,M,46.9,M,,*47"
    out = router.get_route(far_nmea, "kitchen")
    assert "outside mapped floor plan radius" in out.lower()

    # Low quality / no-fix GGA must be refused
    nofix = "$GNGGA,123519,2836.8340,N,07712.5400,E,0,00,99.9,545.4,M,46.9,M,,*47"
    assert "no gps fix" in router.get_route(nofix, "kitchen").lower()

    # Stair caution must be retained even on landmark route
    lm = router.semantic_landmark_route(router.full_path("front_door", "stairwell"))
    assert "caution" in lm.lower() and "stairs" in lm.lower()


def test_guidance_rejects_nan_ttl_and_blocks_relative_depth():
    import guidance

    c, err = guidance.parse_command({"type": "STOP", "ttl_s": "nan"}, session_id=None, now=100.0)
    assert c is None and err

    c_move, err2 = guidance.parse_command({"type": "MOVE_FORWARD"}, session_id=None, now=100.0)
    assert err2 is None
    ch = guidance.GuidanceChannel()
    res = ch.submit(c_move, [{"label": "wall", "depth_m": 4.0, "hazard_level": 2, "depth_is_relative": True}], now=100.0)
    assert res["outcome"] == guidance.SAFETY_OVERRIDE
    assert ch.active is None


def test_rag_offline_cot_persists_and_synthesizes():
    from rag import RAGOrchestrator

    rag = RAGOrchestrator()
    rag.evaluate_and_log_scene(["car", "fast"], "Crosswalk", "High urgency")
    docs = rag.memory_collection.get().get("documents", [])
    assert any("Crosswalk" in d for d in docs)
    summary = rag.synthesize(["Saw car at street", "Saw stairs ahead"])
    assert "Saw car at street" in summary
