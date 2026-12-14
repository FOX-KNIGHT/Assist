"""Voice command, language, voice profile, manual, and cross-lingual recall endpoints."""

import asyncio
import os
import socket as std_socket
import time

from fastapi import APIRouter, Depends
from pydantic import BaseModel

import assistant_state
import face_registration
import speech_arbiter
from audio import TTSMixer
from auth_dep import verify_api_key

router = APIRouter()


def _main():
    import main
    return main


class LanguageConfig(BaseModel):
    lang: str


@router.post("/api/set_language", dependencies=[Depends(verify_api_key)])
async def set_language(payload: LanguageConfig):
    """Feature 76: Multilingual Indic TTS."""
    m = _main()
    requested = str(payload.lang).strip().lower()
    resolved = TTSMixer.resolve_language(payload.lang)
    m.manager.preferred_language = resolved
    name = TTSMixer.INDIC_LANGUAGES.get(resolved, resolved)

    recognised = (resolved != "en") or requested in ("en", "english")
    if not recognised:
        return {
            "status": f"'{payload.lang}' is not supported; falling back to {name}.",
            "lang": resolved,
            "supported": TTSMixer.INDIC_LANGUAGES,
        }
    return {"status": f"Language switched to {name}", "lang": resolved}


class VoiceProfileConfig(BaseModel):
    gender: str = None
    rate: int = None
    verbosity: str = None


@router.post("/api/set_voice_profile", dependencies=[Depends(verify_api_key)])
async def set_voice_profile(payload: VoiceProfileConfig):
    """Unified validated endpoint for voice gender, speaking rate, and verbosity."""
    m = _main()
    result = m.manager.tts_mixer.set_voice_profile(
        gender=payload.gender, rate=payload.rate, verbosity=payload.verbosity
    )
    if not result["applied"] and result["warnings"]:
        return {"status": "; ".join(result["warnings"]), **result}
    parts = [f"{k}={v}" for k, v in result["applied"].items()]
    status_txt = f"Voice profile updated: {', '.join(parts)}." if parts else "No changes requested."
    if result["warnings"]:
        status_txt += " " + " ".join(result["warnings"])
    return {"status": status_txt, **result}


class VoiceQuery(BaseModel):
    query: str


@router.get("/api/voice/state", dependencies=[Depends(verify_api_key)])
def voice_state():
    """VOICE-03: whether the assistant holds the conversational floor."""
    m = _main()
    snap = m._assistant.snapshot()
    snap["face_dialogue_awaiting"] = m._face_dialogue.awaiting_answer
    snap["holds_floor"] = bool(snap["holds_floor"] or snap["face_dialogue_awaiting"])
    return snap


@router.post("/api/voice_query", dependencies=[Depends(verify_api_key)])
async def voice_query(payload: VoiceQuery):
    m = _main()
    mgr = m.manager
    query_lower = payload.query.lower()
    response_text = ""

    if m._face_dialogue.awaiting_answer:
        consumed, reply, name = m._face_dialogue.handle_utterance(payload.query)
        if consumed:
            if name:
                m._assistant.registration_finished()
            elif reply == face_registration.PROMPT_NAME:
                m._assistant.registration_confirmed()
            elif reply == face_registration.REPLY_CANCELLED:
                m._assistant.registration_finished()
            if name:
                frame = m._face_dialogue.pending_frame_jpeg
                ok = await m._enrol_face(frame, name) if frame else False
                reply = m._face_dialogue.enrolment_done(name, ok)
            mgr.tts_mixer.generate_speech(reply, urgency=2, kind=speech_arbiter.INTERACTION)
            mgr.xai.log_reasoning("Face registration dialogue", reply)
            return {"response": reply}

    _q = query_lower.strip().strip(".!?")
    if any(
        k in _q
        for k in (
            "register this person", "register this guy", "remember this person",
            "recognize this person", "recognise this person", "register them", "who is this",
        )
    ):
        _n_faces = m._face_dialogue.last_face_count
        latest_frame = getattr(mgr, "_last_frame_jpeg", None)
        if _n_faces == 0:
            response_text = face_registration.REPLY_NO_FACE
        elif _n_faces >= face_registration.MULTI_FACE_PAUSE_AT:
            response_text = face_registration.REPLY_MULTI_MANUAL
        elif not latest_frame:
            response_text = "No recent camera frame is available yet. Hold still for a second and try again."
        else:
            m._face_dialogue.request_manual_registration()
            m._face_dialogue.pending_frame_jpeg = latest_frame
            m._assistant.ask_registration()
            response_text = "Alright. What should I call this person?"
            m._face_dialogue.state = face_registration.AWAITING_NAME
            m._face_dialogue._asked_at = m._face_dialogue._clock()
        m.logger.info(f"[VOICE_SM] MANUAL_REGISTRATION faces={_n_faces} STATE={m._assistant.state}")
        mgr.tts_mixer.generate_speech(response_text, urgency=2, kind=speech_arbiter.INTERACTION)
        return {"response": response_text, "state": m._assistant.state, "faces_visible": _n_faces}

    _voice_reply = m._try_voice_setting(_q)
    if _voice_reply is not None:
        m.logger.info(f"[VOICE_SM] VOICE_SETTING cmd={_q!r} reply={_voice_reply!r}")
        mgr.tts_mixer.generate_speech(_voice_reply, urgency=2, kind=speech_arbiter.INTERACTION)
        return {"response": _voice_reply, "state": m._assistant.state}

    _cmd = query_lower.strip().strip(".!?")
    if any(k in _cmd for k in ("start navigation", "begin navigation", "navigate", "start walking")) or _cmd in (
        "start", "go", "begin"
    ):
        if m._assistant.navigation_running:
            response_text = assistant_state.NAV_ALREADY_TEXT
        else:
            m._assistant.start_navigation()
            response_text = assistant_state.NAV_STARTED_TEXT
        m.logger.info(f"[VOICE_SM] ACTION=start_navigation STATE={m._assistant.state}")
        mgr.tts_mixer.generate_speech(response_text, urgency=2, kind=speech_arbiter.INTERACTION)
        return {"response": response_text, "state": m._assistant.state}

    elif any(k in _cmd for k in ("stop navigation", "pause navigation", "stop navigating")):
        m._assistant.stop_navigation()
        response_text = "Navigation stopped. Say start navigation when you are ready."
        m.logger.info(f"[VOICE_SM] ACTION=stop_navigation STATE={m._assistant.state}")
        mgr.tts_mixer.generate_speech(response_text, urgency=2, kind=speech_arbiter.INTERACTION)
        return {"response": response_text, "state": m._assistant.state}

    elif any(k in _cmd for k in ("change settings", "open settings", "settings", "voice settings")):
        m._assistant.open_settings()
        response_text = assistant_state.SETTINGS_OPEN_TEXT
        m.logger.info(f"[VOICE_SM] ACTION=open_settings STATE={m._assistant.state}")
        mgr.tts_mixer.generate_speech(response_text, urgency=2, kind=speech_arbiter.INTERACTION)
        return {"response": response_text, "state": m._assistant.state}

    elif any(k in _cmd for k in ("what can you do", "what commands", "help me", "available commands")) or _cmd == "help":
        response_text = assistant_state.HELP_TEXT
        m.logger.info(f"[VOICE_SM] ACTION=help STATE={m._assistant.state}")
        mgr.tts_mixer.generate_speech(response_text, urgency=2, kind=speech_arbiter.INTERACTION)
        return {"response": response_text, "state": m._assistant.state}

    elif m._assistant.state == assistant_state.SETTINGS_MENU:
        _reply = m._handle_settings_answer(_cmd)
        m.logger.info(f"[VOICE_SM] ACTION=settings_answer STATE={m._assistant.state} reply={_reply!r}")
        mgr.tts_mixer.generate_speech(_reply, urgency=2, kind=speech_arbiter.INTERACTION)
        return {"response": _reply, "state": m._assistant.state}

    if "enable privacy mode" in query_lower:
        m.g_privacy_mode = True
        response_text = "Enabling Local-Only Privacy Mode."
        secret = os.environ["IPC_SECRET"]
        sock = std_socket.socket(std_socket.AF_INET, std_socket.SOCK_DGRAM)
        try:
            sock.sendto(f"AUTH {secret}|PRIVACY_ON".encode("utf-8"), ("127.0.0.1", 5557))
        finally:
            sock.close()
    elif payload.query.strip() == "__wake_ack__":
        m._assistant.wake()
        response_text = assistant_state.ACK_TEXT
        m.logger.info(
            f"[VOICE_SM] WAKE_WORD_DETECTED -> LISTENING_STARTED "
            f"STATE={m._assistant.state} holds_floor={m._assistant.holds_floor}"
        )
    elif "disable privacy mode" in query_lower:
        m.g_privacy_mode = False
        response_text = "Disabling Privacy Mode."
        secret = os.environ["IPC_SECRET"]
        sock = std_socket.socket(std_socket.AF_INET, std_socket.SOCK_DGRAM)
        try:
            sock.sendto(f"AUTH {secret}|PRIVACY_OFF".encode("utf-8"), ("127.0.0.1", 5557))
        finally:
            sock.close()
    elif any(
        phrase in query_lower
        for phrase in ("switch to", "change language to", "speak in", "set language to", "navigate in")
    ) and any(name.lower() in query_lower for name in TTSMixer.INDIC_LANGUAGES.values()):
        matched_name = next(
            (name for name in TTSMixer.INDIC_LANGUAGES.values() if name.lower() in query_lower),
            "English",
        )
        resolved = TTSMixer.resolve_language(matched_name)
        mgr.preferred_language = resolved
        response_text = f"Language switched to {TTSMixer.INDIC_LANGUAGES.get(resolved, resolved)}."
    elif any(
        phrase in query_lower
        for phrase in ("male voice", "female voice", "use a male", "use a female", "switch to male", "switch to female")
    ):
        gender = "female" if "female" in query_lower else "male"
        result = mgr.tts_mixer.set_voice_profile(gender=gender)
        no_engine = any("saved and will take effect" in w for w in result["warnings"])
        if result["applied"] and not no_engine:
            response_text = f"Switching to a {gender} voice."
        elif result["applied"] and no_engine:
            response_text = f"No voice engine is active right now, so I've saved {gender} for later."
        else:
            response_text = "; ".join(result["warnings"]) or "Could not change voice."
    elif any(
        phrase in query_lower
        for phrase in (
            "speak faster", "talk faster", "speed up", "increase speed", "faster please",
            "speak slower", "talk slower", "slow down", "decrease speed", "slower please",
        )
    ):
        faster = any(w in query_lower for w in ("faster", "speed up", "increase speed"))
        step = 20 if faster else -20
        current = getattr(mgr.tts_mixer, "base_speech_rate", 150)
        target = max(90, min(260, int(current) + step))
        if target == current:
            response_text = "That is already as fast as I go." if faster else "That is already as slow as I go."
        else:
            result = mgr.tts_mixer.set_voice_profile(rate=target)
            response_text = (
                ("Speaking faster." if faster else "Speaking slower.")
                if result["applied"]
                else ("; ".join(result["warnings"]) or "Could not change my speed.")
            )
    elif any(
        phrase in query_lower
        for phrase in (
            "be brief", "be concise", "concise mode", "keep it short", "less detail", "shorter",
            "more detail", "be descriptive", "descriptive mode", "be more detailed", "tell me more", "explain more",
        )
    ):
        concise = any(w in query_lower for w in ("brief", "concise", "short", "less detail"))
        mode = "concise" if concise else "descriptive"
        result = mgr.tts_mixer.set_voice_profile(verbosity=mode)
        if result["applied"]:
            response_text = "I'll keep it short." if concise else "I'll give you more detail."
        else:
            response_text = "; ".join(result["warnings"]) or "Could not change how much I say."
    elif "why" in query_lower:
        response_text = mgr.xai.query_why()
    elif any(
        phrase in query_lower
        for phrase in ("how do you", "how does", "what can you", "explain yourself", "manual", "help me use")
    ):
        response_text = await asyncio.to_thread(mgr.rag_orchestrator.interactive_voice_manual, payload.query)
    elif " then " in query_lower and any(v in query_lower for v in ("go", "walk", "find", "get")):
        steps = mgr.planner.plan(payload.query)
        if steps:
            response_text = f"Plan set: {len(steps)} steps. Starting with {steps[0]['action']} {steps[0]['target']}."
        else:
            response_text = "I could not turn that into steps I can follow."
    elif "take me back" in query_lower or "waypoint" in query_lower:
        response_text = mgr.routing_engine.bearing_to_waypoint((0.0, 0.0))["instruction"]
    elif "where" in query_lower:
        words = query_lower.split()
        obj = words[-1].strip("?.") if words else "object"
        response_text = await asyncio.to_thread(mgr.rag_orchestrator.query_object, obj)
    elif "describe" in query_lower or "look like" in query_lower:
        _cues = mgr.last_visual_cues
        _cue_age = time.time() - mgr.last_visual_cues_ts if mgr.last_visual_cues_ts else None
        if _cues and _cue_age is not None and _cue_age < 10.0:
            response_text = await asyncio.to_thread(mgr.routing_engine.generative_aesthetic_description, _cues)
        else:
            response_text = "I cannot describe the scene right now — the camera has not sent me a recent view."
    else:
        response_text = await asyncio.to_thread(m.zero_shot_fallback_agent, "Current environment", payload.query)

    print(f"[XAI Voice Response] {response_text}")
    mgr.tts_mixer.play_spatial_audio(response_text)
    return {"response": response_text}


class ManualQuery(BaseModel):
    question: str


@router.post("/api/manual", dependencies=[Depends(verify_api_key)])
async def voice_manual(payload: ManualQuery):
    m = _main()
    answer = await asyncio.to_thread(m.manager.rag_orchestrator.interactive_voice_manual, payload.question)
    m.manager.tts_mixer.play_spatial_audio(answer, urgency=1)
    return {"answer": answer}


class CrossLingualQuery(BaseModel):
    query: str
    source_lang: str = "auto"


@router.post("/api/cross_lingual_query", dependencies=[Depends(verify_api_key)])
async def cross_lingual_query(payload: CrossLingualQuery):
    m = _main()
    return await asyncio.to_thread(m.manager.rag_orchestrator.cross_lingual_query, payload.query, payload.source_lang)


class MoodQuery(BaseModel):
    mood: str
    n_results: int = 3


@router.post("/api/mood_recall", dependencies=[Depends(verify_api_key)])
async def mood_recall(payload: MoodQuery):
    m = _main()
    return await asyncio.to_thread(
        m.manager.rag_orchestrator.emotionally_aligned_recall, payload.mood, payload.n_results
    )
