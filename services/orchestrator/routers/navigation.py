"""Remote operator guidance, multi-step planning, waypoints, and graph routing APIs."""

import json
import time

from fastapi import APIRouter, Depends
from pydantic import BaseModel

import guidance
import speech_arbiter
from auth_dep import verify_api_key

router = APIRouter()


def _main():
    import main
    return main


class GuidanceRequest(BaseModel):
    type: str
    session_id: "str | None" = None
    command_id: "str | None" = None
    direction_deg: "float | None" = None
    distance_m: "float | None" = None
    ttl_s: float = guidance.DEFAULT_TTL_S
    operator: "str | None" = None


@router.post("/api/guidance", dependencies=[Depends(verify_api_key)])
async def submit_guidance(req: GuidanceRequest):
    """ADMIN-06: an operator REQUESTS; local perception decides."""
    m = _main()
    mgr = m.manager
    now = time.time()
    live_session = m._live_session_id()
    cmd, err = guidance.parse_command(req.model_dump(), session_id=live_session, now=now)
    if err:
        m.logger.warning(f"[GUIDANCE] rejected: {err}")
        return {"outcome": guidance.REJECTED, "reason": err, "command_id": req.command_id}

    # Fail closed on movement commands if NO camera frame has arrived yet OR perception is stale (>2.0s).
    last_frame_mono_ts = getattr(mgr, "last_frame_mono_ts", None)
    now_mono = time.monotonic()
    last_age_s = getattr(mgr, "last_frame_age_s", None)
    no_frame_yet = last_frame_mono_ts is None
    stale_reason = None
    if cmd.type not in (guidance.STOP, guidance.CANCEL):
        if no_frame_yet:
            stale_reason = "no camera frame received yet; refusing movement instruction"
        elif isinstance(last_frame_mono_ts, (int, float)) and (now_mono - last_frame_mono_ts) > 2.0:
            stale_reason = f"perception frame stale ({now_mono - last_frame_mono_ts:.1f}s); refusing movement instruction"
        elif isinstance(last_age_s, (int, float)) and last_age_s > 2.0:
            stale_reason = f"perception frame stale ({last_age_s:.1f}s); refusing movement instruction"
    if stale_reason:
        result = {
            "outcome": guidance.SAFETY_OVERRIDE,
            "speak": "Stop.",
            "command_id": cmd.command_id,
            "reason": stale_reason,
        }
        mgr.tts_mixer.generate_speech("Stop.", urgency=5, kind=speech_arbiter.CRITICAL)
        await mgr.broadcast_telemetry(json.dumps({"type": "guidance_status", "data": {**result, "session_id": live_session}}))
        return result

    result = m._guidance.submit(cmd, m._last_detections, now=now, session_id=live_session)
    m.logger.info(f"[GUIDANCE] {result['outcome'].upper()} id={result['command_id']} type={cmd.type} reason={result['reason']}")

    if result.get("speak"):
        _override = result["outcome"] == guidance.SAFETY_OVERRIDE
        mgr.tts_mixer.generate_speech(
            result["speak"],
            urgency=5 if _override else 2,
            kind=speech_arbiter.CRITICAL if _override else speech_arbiter.INTERACTION,
        )

    await mgr.broadcast_telemetry(json.dumps({"type": "guidance_status", "data": {**result, "session_id": live_session}}))
    return result


@router.get("/api/guidance/status", dependencies=[Depends(verify_api_key)])
def guidance_status():
    return _main()._guidance.status(time.time())


class GoalRequest(BaseModel):
    goal: str


@router.post("/api/plan_goal", dependencies=[Depends(verify_api_key)])
async def plan_goal(payload: GoalRequest):
    mgr = _main().manager
    steps = mgr.planner.plan(payload.goal)
    if not steps:
        return {"steps": [], "spoken": "I could not turn that into steps I can follow."}
    first = steps[0]
    spoken = f"Plan set: {len(steps)} step{'s' if len(steps) != 1 else ''}. Starting with {first['action']} {first['target']}."
    mgr.tts_mixer.play_spatial_audio(spoken, urgency=2)
    return {"steps": steps, "spoken": spoken}


@router.get("/api/plan_status", dependencies=[Depends(verify_api_key)])
async def plan_status():
    mgr = _main().manager
    return {"steps": mgr.planner.steps, "current": mgr.planner.current_step(), "suspended": mgr.planner.suspended}


class WaypointRequest(BaseModel):
    label: str
    x: float = 0.0
    y: float = 0.0
    heading_deg: float = 0.0


@router.post("/api/waypoint", dependencies=[Depends(verify_api_key)])
async def drop_waypoint(payload: WaypointRequest):
    mgr = _main().manager
    waypoint = mgr.routing_engine.drop_waypoint(payload.label, (payload.x, payload.y), payload.heading_deg)
    mgr.tts_mixer.play_spatial_audio(f"Waypoint dropped: {payload.label}.", urgency=1)
    return {"waypoint": waypoint}


@router.get("/api/waypoint/bearing", dependencies=[Depends(verify_api_key)])
async def waypoint_bearing(x: float = 0.0, y: float = 0.0, label: str = ""):
    mgr = _main().manager
    result = mgr.routing_engine.bearing_to_waypoint((x, y), label)
    mgr.tts_mixer.play_spatial_audio(result["instruction"], urgency=2)
    return result


class TraversalRecord(BaseModel):
    origin: str
    destination: str


@router.post("/api/record_traversal", dependencies=[Depends(verify_api_key)])
async def record_traversal(payload: TraversalRecord):
    mgr = _main().manager
    count = mgr.independence_mode.record_traversal(payload.origin, payload.destination)
    return {
        "traversals": count,
        "suppressing": mgr.independence_mode.should_suppress_guidance(payload.origin, payload.destination),
        "status": mgr.independence_mode.status(payload.origin, payload.destination),
    }


class RouteCritiqueRequest(BaseModel):
    destination: str
    current_location: str = "front_door"
    objective: str = "SAFEST"
    weather: str = "clear"


@router.post("/api/route_critique", dependencies=[Depends(verify_api_key)])
async def route_critique(payload: RouteCritiqueRequest):
    mgr = _main().manager
    path = mgr.routing_engine.full_path(payload.current_location, payload.destination, payload.objective)
    if not path:
        return {"path": [], "objections": ["I cannot find a route to critique."], "recommendation": "reconsider"}
    critique = mgr.devils_advocate.critique(path, graph=mgr.routing_engine.graph, weather=payload.weather)
    critique["path"] = path
    critique["landmark_route"] = mgr.routing_engine.semantic_landmark_route(path)
    return critique


class MicroBranchRequest(BaseModel):
    current_node: str
    destination: str
    blocked_from: str
    blocked_to: str
    objective: str = "SAFEST"


@router.post("/api/micro_branch", dependencies=[Depends(verify_api_key)])
async def micro_branch(payload: MicroBranchRequest):
    mgr = _main().manager
    result = mgr.routing_engine.micro_branch(
        payload.current_node, payload.destination, (payload.blocked_from, payload.blocked_to), payload.objective
    )
    mgr.tts_mixer.play_spatial_audio(result["spoken"], urgency=4)
    return result


class PlatoonRequest(BaseModel):
    x: float = 0.0
    y: float = 0.0
    speed_mps: float = 1.2
    peers: list = []


@router.post("/api/platoon_step", dependencies=[Depends(verify_api_key)])
async def platoon_step(payload: PlatoonRequest):
    mgr = _main().manager
    result = mgr.routing_engine.platoon_step((payload.x, payload.y), payload.peers, payload.speed_mps)
    if result.get("stragglers"):
        mgr.tts_mixer.play_spatial_audio(result["spoken"], urgency=4)
    return result


class CalendarRequest(BaseModel):
    events: list = []


@router.post("/api/workspace_schedule", dependencies=[Depends(verify_api_key)])
async def workspace_schedule(payload: CalendarRequest):
    mgr = _main().manager
    result = mgr.routing_engine.workspace_orchestration(payload.events)
    if result.get("leave_now"):
        mgr.tts_mixer.play_spatial_audio(result["spoken"], urgency=3)
    return result
