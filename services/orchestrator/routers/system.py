"""System health, honesty reporting, emergency dispatch, and session cleanup routes."""

import asyncio
import json
import os
import shutil
import sys

from fastapi import APIRouter, Depends, Security
from pydantic import BaseModel

import memory_consolidation
from auth_dep import verify_api_key

router = APIRouter()


def _main():
    import main
    return main


def _laptop_playback_available() -> bool:
    """Whether local audio output can make a sound on THIS machine."""
    if sys.platform == "darwin" and shutil.which("afplay"):
        return True
    try:
        import sounddevice  # noqa: F401
        return True
    except Exception:
        pass
    try:
        import simpleaudio  # noqa: F401
        return True
    except Exception:
        pass
    return any(shutil.which(player) for player in ("ffplay", "avplay", "aplay", "ffmpeg"))


@router.get("/api/audio/status", dependencies=[Depends(verify_api_key)])
async def audio_status():
    """AUDIO-02/08. Whether spoken guidance is actually reaching the phone."""
    m = _main()
    mixer = m.manager.tts_mixer
    status = mixer.phone_audio_client.status()
    return {
        "audio_output_target": mixer.audio_output_target,
        "phone_audio": status,
        "diagnosis": (
            None if status["connected"] and mixer.audio_output_target != "laptop"
            else "AUDIO_OUTPUT_TARGET=laptop — the phone is never sent anything."
            if mixer.audio_output_target == "laptop"
            else f"No connection to {status['host']}:{status['port']}. "
                 f"Check: (1) capture is running in the phone app — it binds :9001 with the "
                 f"session, not with the app; (2) `adb forward tcp:9101 tcp:9001` has been run; "
                 f"(3) on wireless, PHONE_AUDIO_HOST is the phone's LAN address. "
                 f"Last error: {status['last_error']}"
        ),
        "laptop_playback_available": _laptop_playback_available(),
    }


@router.get("/api/honesty_status", dependencies=[Depends(verify_api_key)])
async def honesty_status():
    """Authenticated endpoint returning machine-readable feature verification status."""
    m = _main()
    features_path = os.path.join(m.BASE_DIR_FOR_ADMIN, "features.json")

    def _read_features():
        with open(features_path, "r", encoding="utf-8") as f:
            return json.load(f)

    try:
        data = await asyncio.to_thread(_read_features)
        return {"status": "success", "features": data}
    except Exception as e:
        return {"status": "error", "message": str(e)}


class EmergencyDispatch(BaseModel):
    alert_type: str
    confidence_score: float
    user_id: str


@router.post("/api/emergency_dispatch", dependencies=[Depends(verify_api_key)])
async def emergency_dispatch(payload: EmergencyDispatch):
    m = _main()
    mgr = m.manager
    print(f"[EMERGENCY DISPATCH] Alert Type: {payload.alert_type}, User: {payload.user_id}, Confidence: {payload.confidence_score}")

    if payload.alert_type == "CAREGIVER_HALT":
        mgr.assistance_paused = True
        mgr.tts_mixer.play_spatial_audio(
            "Caregiver override. Remote halt received. Routine guidance paused, but critical alerts remain active.",
            urgency=5,
        )
        return {"status": "Routine guidance paused — critical alerts remain active", "sms_status": "Not required"}
    if payload.alert_type == "CAREGIVER_RESUME":
        mgr.assistance_paused = False
        mgr.tts_mixer.play_spatial_audio("Caregiver override lifted. Resuming normal assistance.", urgency=3)
        return {"status": "Assistance resumed", "sms_status": "Not required"}
    if payload.alert_type == "CAREGIVER_SAFE_HAVEN_ROUTE":
        origin = mgr.last_gps_nmea or ""
        route_msg = await asyncio.to_thread(mgr.routing_engine.safe_haven_emergency_routing, True, origin)
        mgr.tts_mixer.play_spatial_audio(route_msg, urgency=4)
        return {"status": "Routing user to Safe Haven", "route": route_msg, "sms_status": "Not required"}

    mgr.tts_mixer.play_spatial_audio(f"EMERGENCY. SOS Dispatch triggered. Alert type: {payload.alert_type}.", urgency=5)

    sms_status = "Skipped (Twilio not configured)"
    if m.twilio_configured and m.twilio_client is not None:
        try:
            msg_body = (
                f"BLIND ASSISTANT SOS: {payload.alert_type}\n"
                f"Confidence: {payload.confidence_score}\n"
                f"User: {payload.user_id}"
            )

            def _send_sms():
                return m.twilio_client.messages.create(
                    body=msg_body,
                    from_=m.TWILIO_FROM_NUMBER,
                    to=m.EMERGENCY_CONTACT_NUMBER,
                )

            message = await asyncio.to_thread(_send_sms)
            print(f"[SOS DISPATCH] SMS sent via Twilio. SID: {message.sid}")
            sms_status = "Sent via Twilio"
        except Exception as e:
            print(f"[SOS DISPATCH ERROR] Twilio failed: {e}")
            sms_status = f"Failed ({e})"
    else:
        print("[SOS DISPATCH WARNING] Twilio credentials missing. SMS NOT SENT. (See SC-01)")

    return {"status": "Emergency dispatch received", "sms_status": sms_status}


@router.post("/api/end_trip", dependencies=[Depends(verify_api_key)])
async def end_trip():
    m = _main()
    rag = m.manager.rag_orchestrator

    def _run_end_trip():
        all_docs = rag.memory_collection.get()
        raw_logs = all_docs.get("documents", [])
        recent_logs = raw_logs[-30:] if raw_logs else []
        wisdom = memory_consolidation.consolidate_daily_memories(recent_logs)
        debrief = memory_consolidation.post_trip_spatial_debriefing(recent_logs)
        return {"wisdom": wisdom, "debrief": debrief}

    return await asyncio.to_thread(_run_end_trip)


@router.post("/api/memory_cleanup", dependencies=[Depends(verify_api_key)])
async def memory_cleanup():
    m = _main()
    await asyncio.to_thread(m.manager.rag_orchestrator.forgetting_curve_cleanup)
    return {"status": "Memory forgetting curve cleanup triggered."}
