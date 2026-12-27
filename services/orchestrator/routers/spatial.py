"""Spatial state, physics, perception analysis, temporal graph, and VQA routes."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import perception
import spatial_state
from auth_dep import verify_api_key

router = APIRouter()


def _main():
    import main
    return main


@router.post("/trigger_vqa", dependencies=[Depends(verify_api_key)])
async def trigger_vqa(mode: str, args: str = ""):
    mgr = _main().manager
    mgr.vqa_mode = mode
    mgr.expected_medication = args
    return {"status": f"VQA Cognitive Mode '{mode}' Armed for next frame."}


@router.get("/api/spatial", dependencies=[Depends(verify_api_key)])
def spatial_snapshot():
    m = _main()
    return m._last_spatial or {
        "schema": spatial_state.SPATIAL_SCHEMA_VERSION,
        "objects": [],
        "source_frame_id": None,
        "session_id": m._live_session_id(),
        "age_ms": None,
    }


class PhysicsRequest(BaseModel):
    type: str
    params: dict = {}


@router.post("/api/physics", dependencies=[Depends(verify_api_key)])
async def physics(payload: PhysicsRequest):
    """Direct access to all 12 physics capabilities."""
    m = _main()
    result = await m.physics_request({**payload.params, "type": payload.type}, timeout_ms=1000)
    if result.get("status") in ("unavailable", "timeout"):
        raise HTTPException(
            status_code=503,
            detail=f"Physics tier is {result['status']}.",
        )
    return result


class PoetRequest(BaseModel):
    image_b64: str = ""
    scene_tags: list = []


_MAX_IMAGE_B64_CHARS = 10 * 1024 * 1024


@router.post("/api/describe_scene", dependencies=[Depends(verify_api_key)])
async def describe_scene(payload: PoetRequest, mode: str = "poet"):
    m = _main()
    mgr = m.manager
    if len(payload.image_b64) > _MAX_IMAGE_B64_CHARS:
        raise HTTPException(status_code=413, detail="image_b64 exceeds size limit.")
    frame = await asyncio.to_thread(m._decode_b64_frame, payload.image_b64) if payload.image_b64 else None
    if frame is not None and getattr(mgr.cognitive_vision, "vlm_loaded", False):
        description = await asyncio.to_thread(mgr.cognitive_vision.describe_scene_poetically, frame)
        source = "vlm"
    else:
        description = await asyncio.to_thread(
            mgr.routing_engine.generative_aesthetic_description, payload.scene_tags or ["open space"]
        )
        source = "llm" if mgr.routing_engine.llm else "template"

    mgr.tts_mixer.play_spatial_audio(description, urgency=1)
    return {"mode": mode, "description": description, "source": source}


@router.get("/api/temporal_changes", dependencies=[Depends(verify_api_key)])
async def temporal_changes(window_days: float = 14.0):
    mgr = _main().manager
    changes = await asyncio.to_thread(mgr.rag_orchestrator.temporal_summary, window_days)
    return {"window_days": window_days, "changes": changes}


class TemporalObservation(BaseModel):
    entity: str
    location: str
    state: str = "present"


@router.post("/api/temporal_observation", dependencies=[Depends(verify_api_key)])
async def temporal_observation(payload: TemporalObservation):
    mgr = _main().manager
    await asyncio.to_thread(mgr.rag_orchestrator.record_temporal_observation, payload.entity, payload.location, payload.state)
    history = await asyncio.to_thread(mgr.rag_orchestrator.describe_change, payload.entity, payload.location)
    return {"status": "recorded", "history": history}


@router.get("/api/drift_heatmap", dependencies=[Depends(verify_api_key)])
async def drift_heatmap():
    return {"cells": _main().manager.drift_monitor.heatmap()}


class SolarHeadingRequest(BaseModel):
    image_b64: str = ""
    latitude: float
    longitude: float


@router.post("/api/solar_heading", dependencies=[Depends(verify_api_key)])
async def solar_heading(payload: SolarHeadingRequest):
    m = _main()
    if len(payload.image_b64) > _MAX_IMAGE_B64_CHARS:
        raise HTTPException(status_code=413, detail="image_b64 exceeds size limit.")
    frame = await asyncio.to_thread(m._decode_b64_frame, payload.image_b64) if payload.image_b64 else None
    result = await asyncio.to_thread(perception.solar_shadow_heading, frame, payload.latitude, payload.longitude, None)
    if result["usable"]:
        m.manager.tts_mixer.play_spatial_audio(result["note"], urgency=2)
    return result


class FrameAnalysisRequest(BaseModel):
    image_b64: str
    mode: str
    target: str = ""
    expected_count: int | None = None
    known_routes: list = []
    target_bbox: list = []


@router.post("/api/analyze_frame", dependencies=[Depends(verify_api_key)])
async def analyze_frame(payload: FrameAnalysisRequest):
    m = _main()
    mgr = m.manager
    if len(payload.image_b64) > _MAX_IMAGE_B64_CHARS:
        raise HTTPException(status_code=413, detail="image_b64 exceeds size limit.")
    frame = await asyncio.to_thread(m._decode_b64_frame, payload.image_b64)
    if frame is None:
        raise HTTPException(status_code=400, detail="image_b64 did not decode to an image")

    mode = payload.mode.strip().lower()
    if mode == "ocr":
        result = await asyncio.to_thread(perception.ocr_in_the_wild, frame)
        spoken = result.get("text") or result.get("note", "")
    elif mode == "transit":
        result = await asyncio.to_thread(perception.read_bus_number, frame, payload.known_routes)
        spoken = result["announcement"]
    elif mode == "shelf":
        if not payload.target:
            raise HTTPException(status_code=400, detail="shelf mode requires 'target'")
        result = await asyncio.to_thread(perception.shelf_scan, frame, payload.target)
        spoken = result["instruction"]
    elif mode == "pills":
        result = await asyncio.to_thread(perception.count_pills, frame, payload.expected_count)
        spoken = result["message"]
    elif mode == "stairs":
        result = await asyncio.to_thread(perception.staircase_metronome, frame)
        spoken = result["instruction"]
    elif mode == "hand":
        if len(payload.target_bbox) != 4:
            raise HTTPException(status_code=400, detail="hand mode requires target_bbox [x,y,w,h]")
        result = await asyncio.to_thread(perception.micro_navigation, frame, tuple(payload.target_bbox))
        spoken = result["instruction"]
    elif mode == "glare":
        _, result = await asyncio.to_thread(perception.reduce_glare, frame)
        spoken = "Glare reduced." if result["usable"] else "The sun is in the lens; I cannot see reliably right now."
    elif mode == "weather":
        _, result = await asyncio.to_thread(perception.remove_weather_artifacts, frame)
        spoken = "Rain or snow artefacts filtered." if result["applied"] else "No weather artefacts in view."
    else:
        raise HTTPException(status_code=400, detail=f"Unknown mode '{payload.mode}'")

    urgency = 5 if (mode == "pills" and result.get("matches_expected") is False) else 2
    if spoken:
        mgr.tts_mixer.play_spatial_audio(spoken, urgency=urgency)
    return {"mode": mode, "result": result, "spoken": spoken}
