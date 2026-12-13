import os
from dotenv import load_dotenv

load_dotenv()

# Required for Python 3.8+ on Windows to load C++ extensions depending on external DLLs.
#
# BUG-62. The mechanism was right and its default was unusable: `OPENCV_DLL_DIR` had to be set by
# hand, `.env.example` pointed it at `C:\tools\opencv\...`, and with no `.env` at all the
# `elif not opencv_dll_dir: pass` branch made doing nothing the silent default. `blind_vision.pyd`
# then failed with `ImportError: DLL load failed`, the bare `except ImportError` around its import
# swallowed that, and the orchestrator logged `Vision engine offline! C++ core unavailable` — the
# identical message it prints when the extension was never built. You could compile the extension
# successfully and observe no change whatsoever.
#
# Falling back to the repo's own `opencv/build/...` makes it work with no configuration, which is
# where the SDK actually lives once download/extract has been done.
def _has_opencv_dll(path):
    """A directory only counts if it actually holds an `opencv_world*.dll`.

    Existence is not enough, and this is not hypothetical: a real `.env` in this project carried
    `OPENCV_DLL_DIR=C:\\Windows\\System32`. That directory exists, so an `isdir` check passes and
    `add_dll_directory` succeeds — and then the fallback below never runs, because the first
    candidate "worked". The extension still fails to load, and the misconfiguration is invisible.
    """
    import glob
    return bool(path) and os.path.isdir(path) and bool(glob.glob(os.path.join(path, "opencv_world*.dll")))


_opencv_dll_dir = None
if os.name == 'nt':
    _repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _configured = os.environ.get("OPENCV_DLL_DIR")
    _bundled = os.path.join(_repo_root, "opencv", "build", "x64", "vc16", "bin")
    if _configured and not _has_opencv_dll(_configured):
        print(f"[VISION] OPENCV_DLL_DIR={_configured!r} contains no opencv_world*.dll; ignoring it.")
    for _candidate in (_configured, _bundled):
        if _has_opencv_dll(_candidate):
            try:
                os.add_dll_directory(_candidate)
                _opencv_dll_dir = _candidate
                break
            except OSError:
                pass

# SEC-01: Hard fail if IPC_SECRET is not configured or uses default
ipc_secret = os.environ.get("IPC_SECRET")
if not ipc_secret or ipc_secret == "default_secret":
    raise RuntimeError("CRITICAL: IPC_SECRET environment variable is missing or insecure.")

# C-5: Check vision model assets
from model_paths import YOLO_ONNX, HAAR_CASCADE
yolo_dest = YOLO_ONNX
haar_dest = HAAR_CASCADE

import logging
import json
import math
# `time` was only ever imported inside three function bodies. The LATENCY-05 BFT cache and the LATENCY-07
# Julia circuit breaker both need it at module scope (one in a method, one in a module-level
# function), and a missing module-level import surfaces as NameError at the first timeout —
# i.e. only once something is already going wrong. The three local `import time` statements are
# harmless shadows and left alone.
import time
from env_config import env_bool, env_float, env_int, env_str   # CFG-01
import re                                                    # VOICE-06: module scope, see CLAUDE.md on this exact trap
import face_registration                                      # FACE-02
import speech_arbiter                                        # FACE-04: utterance classes
import assistant_state                                        # VOICE-03: the conversational state machine
import spatial_state                                          # ADMIN-05: the operator's aerial view
import guidance                                               # ADMIN-06: safety-arbitrated remote guidance
import concurrent.futures

try:
    from twilio.rest import Client as TwilioClient
    TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID")
    TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN")
    TWILIO_FROM_NUMBER = os.environ.get("TWILIO_FROM_NUMBER")
    # BUG-18 fix: three layers disagreed on the destination-number variable. The Twilio client here
    # read EMERGENCY_CONTACT_NUMBER while Rust's guardian_angel and the caregiver webhook below both
    # read TWILIO_TO_NUMBER — and only the former was documented in .env.example. Operators who set
    # one got a half-working SOS; operators who set both got duplicate SMS from two independent
    # dispatchers. EMERGENCY_CONTACT_NUMBER is now canonical with TWILIO_TO_NUMBER as an alias.
    EMERGENCY_CONTACT_NUMBER = (
        os.environ.get("EMERGENCY_CONTACT_NUMBER") or os.environ.get("TWILIO_TO_NUMBER")
    )
    if all([TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM_NUMBER, EMERGENCY_CONTACT_NUMBER]):
        twilio_client = TwilioClient(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)
        twilio_configured = True
    else:
        twilio_client = None
        twilio_configured = False
except ImportError:
    twilio_client = None
    twilio_configured = False

class JSONFormatter(logging.Formatter):
    def format(self, record):
        log_obj = {
            "timestamp": self.formatTime(record, self.datefmt),
            "level": record.levelname,
            "module": record.module,
            "message": record.getMessage()
        }
        return json.dumps(log_obj)

logger = logging.getLogger("BlindAssistant")
handler = logging.StreamHandler()
handler.setFormatter(JSONFormatter())
logger.addHandler(handler)
logger.setLevel(logging.INFO)
#
# This orchestrator process is the one place already positioned to see everything: Rust and
# Julia are separate OS processes whose only existing channel back here carries structured
# telemetry (TCP heartbeat JSON, ZMQ physics replies), not their free-text console output, so
# there was previously no way to see what they were actually logging without alt-tabbing to
# their own console windows. The C++ vision engine is different — when running as blind_vision.pyd
# (the phone-bridge topology this hub is built for; see VISION_SOURCE in .env.example) it is
# loaded in-process, so its stdout/stderr already flow through *this* process's own stdout for
# free. Boot-System.bat redirects Rust's and Julia's console output to logs/rust.log and
# logs/julia.log; this hub tails those two files, and separately Tees this process's own
# stdout/stderr (which already includes the in-process C++ module's output) into the same ring
# buffer, then broadcasts every new line to the dashboard's telemetry websocket as a
# `{"type": "system_log", ...}` message. A newly-connected dashboard client gets the recent
# history replayed immediately (see connect_telemetry below) so the panel isn't empty on load.
class SystemLogHub:
    MAX_HISTORY = 500

    # LOG-02. A per-source floor, on top of the global ring buffer above.
    #
    # Found by running the stack and connecting a real client to /ws/telemetry: the replayed
    # history contained 294 rust lines, 224 python lines, and **zero julia lines** — on a system
    # where the Julia bridge was up, healthy, and answering physics requests in 0.4 ms.
    #
    # The two are not equally chatty, and nothing accounted for that. Rust's 5-second poll emits
    # five lines per cycle unconditionally ("Checking system health", the motion state, two BFT
    # lines, a blank). Python's capture loop adds one every 5 s while no phone is attached. Julia
    # logs **three lines, at startup, and then never again** — it is a request/response server
    # that says nothing per request. So within about eight minutes the global 500-entry deque is
    # entirely Rust and Python poll chatter, Julia's three lines have been evicted, and every
    # dashboard opened after that point shows nothing from Julia for the rest of the session.
    #
    # That is the same symptom as the LOG-01 buffering bug (an empty Julia pane on a working
    # bridge) reached by a completely different route, which is why fixing one did not fix the
    # other and why both needed finding by running it rather than reading it.
    #
    # Raising MAX_HISTORY would only move the cliff. The fix is to guarantee every source its own
    # recent history regardless of how loud its neighbours are: `recent()` merges the global tail
    # with each source's own last PER_SOURCE_HISTORY entries, deduplicated by sequence number and
    # re-sorted, so a quiet-but-important tier can never be starved out by a noisy one.
    PER_SOURCE_HISTORY = 60
    LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs")
    TAIL_SOURCES = {
        "rust": os.path.join(LOG_DIR, "rust.log"),
        "julia": os.path.join(LOG_DIR, "julia.log"),
        "phone_bridge": os.path.join(LOG_DIR, "phone_bridge.log"),
        # BUG-78 fix: Boot-System.bat redirects the face-recognition sidecar's console output to
        # logs/face_recognition.log (see its [2b] step) but this dict never picked it up, so that
        # log file was written and then never read by anything — the one process among the five
        # Boot-System.bat starts whose output the dashboard's unified log view silently couldn't
        # show, even though the file it needed was sitting right there the whole time.
        "face_recognition": os.path.join(LOG_DIR, "face_recognition.log"),
        # This turn's own addition to Boot-System.bat, wired in immediately rather than repeating
        # BUG-78 (a log file written and never read) on code written in the same sitting as the fix.
        "mic_listener": os.path.join(LOG_DIR, "mic_listener.log"),
    }

    def __init__(self):
        import collections
        self.history: "collections.deque" = collections.deque(maxlen=self.MAX_HISTORY)
        # LOG-02: per-source floor. defaultdict so a source appearing for the first time mid-run
        # (the face-recognition sidecar, started later) needs no registration step.
        self._per_source: "collections.defaultdict" = collections.defaultdict(
            lambda: collections.deque(maxlen=self.PER_SOURCE_HISTORY))
        self._seq = 0
        self._last_sent_seq = 0
        self._file_offsets: dict[str, int] = {}
        try:
            os.makedirs(self.LOG_DIR, exist_ok=True)
        except OSError:
            pass  # best-effort; a log directory we can't create must never block startup

    # Feature-request addition: severity classification for color-coding. The five sources this
    # hub tails have no shared log format to parse structurally — Rust's env_logger, Julia's
    # @warn/@error macros, and this process's own mix of `logger.info(...)` JSON lines and plain
    # `print(...)` statements (every "[TTS ...]"/"[MIC ...]" line from this session's own work)
    # all look different. A keyword heuristic on the rendered line is the honest option here, not
    # a shortcut standing in for a real one: there is no structural parser that would work
    # uniformly across five independently-formatted sources without maintaining five separate
    # per-language parsers for a feature whose whole point is a quick visual scan.
    _ERROR_MARKERS = ("error", "exception", "traceback", "fatal", "critical", "failed", "crash")
    _WARN_MARKERS = ("warn", "degraded", "retry", "fallback", "skipped", "rejected", "timeout",
                     "dropped", "unavailable", "offline", "disabled")
    _JSON_LEVEL_MAP = {"DEBUG": "INFO", "INFO": "INFO", "WARNING": "WARN", "WARN": "WARN",
                        "ERROR": "ERROR", "CRITICAL": "ERROR"}

    @classmethod
    def _classify_level(cls, line: str) -> str:
        # This process's own `logger.info/warning/error(...)` calls (JSONFormatter, above) are
        # structured and say their real level outright — caught by my own test against this
        # session's actual log lines, which is also what caught "dropped" being missing from the
        # keyword list below in the first place. Preferred over the heuristic whenever a line
        # parses as JSON with a recognisable level; the heuristic is the honest fallback for the
        # four sources (Rust, Julia, raw `print(...)`) that were never going to be JSON.
        stripped = line.strip()
        if stripped.startswith("{"):
            try:
                parsed = json.loads(stripped)
                mapped = cls._JSON_LEVEL_MAP.get(str(parsed.get("level", "")).upper())
                if mapped:
                    return mapped
            except (json.JSONDecodeError, AttributeError):
                pass
        lowered = line.lower()
        if any(m in lowered for m in cls._ERROR_MARKERS):
            return "ERROR"
        if any(m in lowered for m in cls._WARN_MARKERS):
            return "WARN"
        return "INFO"

    def append(self, source: str, line: str):
        line = line.rstrip("\r\n")
        if not line.strip():
            return
        self._seq += 1
        entry = {
            "type": "system_log",
            "source": source,
            "line": line,
            "seq": self._seq,
            "level": self._classify_level(line),
        }
        self.history.append(entry)
        # LOG-02: the same dict object in both deques, not a copy — `recent()` dedups by `seq`,
        # and two copies of one entry that could drift apart would be strictly worse than one.
        self._per_source[source].append(entry)

    def recent(self) -> list:
        """Snapshot for replaying to a newly-connected dashboard client.

        LOG-02: the global tail PLUS every source's own recent history, so a quiet tier (Julia
        logs three lines at startup and nothing after) is still represented on a dashboard opened
        an hour into the session. Deduplicated by `seq` and re-sorted, so the replay is in true
        emission order and a client's `seenLogSeqs` dedup sees each line exactly once.
        """
        merged = {entry["seq"]: entry for entry in self.history}
        for entries in self._per_source.values():
            for entry in entries:
                merged.setdefault(entry["seq"], entry)
        return [merged[seq] for seq in sorted(merged)]

    async def tail_files_once(self):
        for source, path in self.TAIL_SOURCES.items():
            try:
                if not os.path.exists(path):
                    continue
                size = os.path.getsize(path)
                offset = self._file_offsets.get(path, 0)
                if size < offset:
                    offset = 0  # file was truncated or rotated since we last looked
                if size > offset:
                    with open(path, "r", encoding="utf-8", errors="replace") as f:
                        f.seek(offset)
                        new_text = f.read()
                    self._file_offsets[path] = size
                    for line in new_text.splitlines():
                        self.append(source, line)
            except Exception:
                pass  # a tailing hiccup on one file must never affect the real pipeline

    async def broadcast_new_entries(self, manager: "ConnectionManager"):
        # Iterating the whole (max 500-entry) deque every cycle and filtering by sequence number
        # is simpler and safer than tracking positions, which a maxlen deque's silent eviction of
        # old entries would make easy to get subtly wrong.
        for entry in list(self.history):
            if entry["seq"] > self._last_sent_seq:
                self._last_sent_seq = entry["seq"]
                await manager.broadcast_telemetry(json.dumps(entry))


system_log_hub = SystemLogHub()


class _StdoutTee:
    """Wraps sys.stdout/sys.stderr so every write also lands in the log hub, without changing
    what actually appears in the terminal. print() and logging.StreamHandler both call write()
    with arbitrary chunks (not necessarily one full line at a time), so this buffers until a
    newline before handing a line to the hub."""

    def __init__(self, real_stream, source_label: str, hub: SystemLogHub):
        self._real = real_stream
        self._source = source_label
        self._hub = hub
        self._buf = ""

    def write(self, s):
        self._real.write(s)
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._hub.append(self._source, line)
        return len(s)

    def flush(self):
        self._real.flush()

    def isatty(self):
        return getattr(self._real, "isatty", lambda: False)()


def _install_stdout_tee():
    import sys
    if not getattr(sys.stdout, "_is_log_hub_tee", False):
        tee_out = _StdoutTee(sys.stdout, "python", system_log_hub)
        tee_out._is_log_hub_tee = True
        sys.stdout = tee_out
    if not getattr(sys.stderr, "_is_log_hub_tee", False):
        tee_err = _StdoutTee(sys.stderr, "python", system_log_hub)
        tee_err._is_log_hub_tee = True
        sys.stderr = tee_err


_install_stdout_tee()


class _HubLoggingHandler(logging.Handler):
    """Feeds logger.info/warning/error(...) calls into the hub directly, rather than relying on
    the stdout/stderr Tee above to catch them. `handler` a few lines up (logging.StreamHandler())
    captured a reference to sys.stderr at construction time, which happened before the Tee was
    installed — the Tee replaces the sys.stderr *name*, it can't retroactively change a stream
    object another handler already grabbed a direct reference to. A dedicated handler sidesteps
    that ordering question entirely instead of depending on getting it right."""

    def __init__(self, hub: SystemLogHub):
        super().__init__()
        self._hub = hub

    def emit(self, record):
        try:
            self._hub.append("python", self.format(record))
        except Exception:
            pass  # logging must never itself raise into the caller


logger.addHandler(_HubLoggingHandler(system_log_hub))

if not os.path.exists(haar_dest) or not os.path.exists(yolo_dest):
    logger.warning("Vision models missing! Please run download_models.py before using vision features.")
else:
    logger.info("Vision models verified present.")

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Depends, HTTPException, Security, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
import uvicorn
import cv2
import numpy as np
import zmq
import zmq.asyncio
import asyncio
import sys

if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import json
import psutil

# Repo root, resolved from this file the way model_paths.py does it - never from CWD, which
# differs between `uv run python run_server.py` and a bare `uvicorn` invocation.
BASE_DIR_FOR_ADMIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Latency-budget constants (see _process_video_frame_inner's Julia physics section and its
# face-recognition gate). This is deliberately a measured, enforced BUDGET, not a claimed
# guarantee: FRAME_BUDGET_MS is the target this pipeline actively protects by shedding
# non-critical work, not a number this system can promise never to exceed regardless of what a
# scene contains — the C++ vision core's own per-frame cost, OS scheduling jitter, and network
# variance to Rust/Julia are all real and outside what shedding *optional* stages can bound.
# What shedding CAN guarantee: hazard detection, TTC, and the alert dispatch above this section
# never wait behind enrichment that a slow frame can no longer afford.
FRAME_BUDGET_MS = 50.0
ENRICHMENT_RESERVE_MS = 15.0   # skip enrichment once less than this much budget remains
ENRICHMENT_TIMEOUT_MS = 30     # per-call cap for the four non-critical Julia physics calls
CRITICAL_PHYSICS_TIMEOUT_MS = 45  # the single TOP-hazard-vehicle TTC call; see its call site.
# LATENCY-07: circuit-breaker state for the Julia physics tier. See `julia_request` for the rationale.
# Three strikes rather than one: a single timeout is normal under a GC pause or a JIT recompile
# (bridge.jl reports a 360 ms warm-up on first request), and opening on that would shed physics
# for a whole second every time Julia hiccups.
# LATENCY-06: minimum wall-clock gap between episodic-memory writes. See the gate in
# _process_video_frame_inner for the measured per-write cost that motivates it.
RAG_SCENE_MIN_INTERVAL_S = env_float("RAG_SCENE_MIN_INTERVAL_S", 3.0)
# UX-02: how often ROUTINE (urgency < 3) guidance re-speaks when its text has not changed.
# 0 disables periodic reconfirmation entirely, which is the default: "everything is fine" needs
# saying once, not every 8 seconds. Hazards at urgency >= 3 keep the original 8 s cadence.
ROUTINE_RECONFIRM_S = env_float("ROUTINE_RECONFIRM_S", 0.0)
# UX-07: minimum gap between ROUTINE (urgency < 3) utterances, even when the text changed. The
# routine decision string flickers frame to frame as detections jitter, and without this floor
# every flicker is narrated. Hazards (urgency >= 3) are exempt.
ROUTINE_MIN_GAP_S = env_float("ROUTINE_MIN_GAP_S", 6.0)
# LATENCY-10: floor between chain-of-thought LLM logs. Each one is a full Ollama generation; at
# 25 fps an ungated dispatch queued ~25 per second onto the detector's own thread pool.
COT_MIN_INTERVAL_S = env_float("COT_MIN_INTERVAL_S", 10.0)

# UX-08: the spoken introduction at boot. Kept as text rather than built from parts so it can be
# translated or reworded in one place, and so it stays short — a long greeting is one the user
# learns to talk over.
GREETING_ENABLED = env_bool("GREETING_ENABLED", True)
GREETING_DELAY_S = env_float("GREETING_DELAY_S", 4.0)
GREETING_TEXT = env_str(
    "GREETING_TEXT",
    "Hello. I am your navigation assistant. I will warn you about obstacles as you walk. "
    "You can ask me to set a destination, or say speak slower, speak faster, or be brief "
    "to change how I talk. How would you like to proceed?")
# UX-03: a frame older than this describes a world that has moved on, so it is not worth speaking
# about. At 1.4 m/s walking pace 600 ms is nearly a metre of travel. Such frames are still fully
# processed (detections, telemetry, the dashboard view stay live) — only the SPOKEN output is
# suppressed, because audio is the one channel the user cannot skim past or ignore.
SPEECH_MAX_FRAME_AGE_MS = env_float("SPEECH_MAX_FRAME_AGE_MS", 600.0)

_JULIA_BREAKER_THRESHOLD = 3
_JULIA_BREAKER_COOLDOWN_S = 5.0
_julia_consecutive_failures = 0
_julia_breaker_opened_at = 0.0
# Deliberately still less than FRAME_BUDGET_MS, not equal to it: even the highest-priority Julia
# call must leave room for the pipeline stages after it (TTS dispatch, telemetry) or "protects
# the critical path" just means "the critical path is the only thing left that's late."
from agents import AgentOrchestrator, ExplainableAI, zero_shot_fallback_agent
from agents import (
    ActivationWatchdog,
    CognitiveLoadMonitor,
    DevilsAdvocateAgent,
    EpistemicUncertaintyQuantifier,
    GeographicDriftMonitor,
    ShadowEvaluatorAgent,
    SocialDynamicsAgent,
    SymbioticHITLAgent,
    TemporalPlanningAgent,
)
import perception
import vision_source
from vision_source import VisionSourceManager, forward_predict
from rag import RAGOrchestrator
from pydantic import BaseModel
import base64
try:
    import blind_vision
except ImportError as _bv_err:
    # Say which of the two it was. "Not built" and "built but its DLLs are unreachable" need
    # completely different fixes, and the old bare `pass` made them indistinguishable.
    if "DLL load failed" in str(_bv_err):
        print(f"[VISION] blind_vision is BUILT but could not load its dependencies "
              f"({_bv_err}). OpenCV DLL dir tried: {_opencv_dll_dir or 'none found'}. "
              f"Set OPENCV_DLL_DIR to the directory holding opencv_world*.dll.")
    else:
        print(f"[VISION] blind_vision extension not available ({_bv_err}). "
              f"Build it with build_ext.bat; the C++ vision tier stays offline until then.")
from vision import CognitiveVisionEngine
from routing import RoutingEngine, ADLMonitor
from audio import AudioProcessor, TTSMixer
import memory_consolidation
import speech_composer   # SPEECH-01
from agents import OODDataShiftDetector
import socket as std_socket
# BUG-43 fix: this was a bare `import pyaudio` at module scope. pyaudio is a compiled extension
# over PortAudio; unlike blind_vision two imports above, it had no try/except, so a machine
# missing the portaudio system library (confirmed live on this pass — pip install pyaudio fails
# outright without portaudio19-dev present) took down the entire backend at process start, not
# just the microphone feature. That's exactly the NFR-8 "single-tier failure degrades, never
# crashes" guarantee this project states elsewhere, violated for real on the audio tier. On a
# fresh Raspberry Pi image this is the default state, not an edge case.
try:
    import pyaudio
    HAS_PYAUDIO = True
except ImportError:
    pyaudio = None
    HAS_PYAUDIO = False
    print("[Audio DSP] pyaudio/portaudio not available. Live microphone ingestion will be skipped.")
import urllib.request
import urllib.parse
import motion_state   # MOTION-01: walking/stopping/standing/sitting sensing

# ---------------------------------------------------------------------------
# FACE-REC integration: lightweight HTTP client to the face recognition
# sidecar (:8001, isolated venv). Feature: person identity announcement.
# Advisory only — a 500ms timeout + silent failure ensure this NEVER blocks
# or delays any TTC / safety decision. Set FACE_REC_ENABLED=1 in .env.
# ---------------------------------------------------------------------------
# MOCK-03. Whether the dev-only ADL demonstration may splice a fabricated hot stove into the
# :5554 scene tags. Off unless DEMO_MODE is explicitly on, per the Honesty pattern.
_ADL_DEMO_INJECTION: bool = os.environ.get("DEMO_MODE", "false").strip().lower() == "true"

_FACE_REC_ENABLED: bool = bool(os.environ.get("FACE_REC_ENABLED", "").strip())
_FACE_REC_URL: str = os.environ.get("FACE_REC_URL", "http://localhost:8001")
# Per-person announcement cooldown: don't repeat the same name for 30 seconds.
_face_last_announced: dict[str, float] = {}
_FACE_ANNOUNCE_COOLDOWN_S: float = 30.0

# FACE-01. How often face recognition may be ATTEMPTED, and how late a frame may be before it is
# not worth attempting at all.
#
# These replace a gate that made the whole feature dead code. It used to run only when fewer than
# `FRAME_BUDGET_MS - ENRICHMENT_RESERVE_MS` = 35 ms had elapsed in the frame — but the measured
# perception stage on this hardware is 93-412 ms (median 248), so that condition was never true.
# The live log is unambiguous: 1442 "[Latency budget] Skipped face recognition" lines and zero
# recognitions, with YOLO detecting a person the whole time. The service worked, the gallery had an
# approved face in it, and the name could not reach the user or the dashboard because the gate in
# front of it could never open.
#
# A per-frame elapsed-time gate was the wrong control anyway. Face recognition runs AFTER every
# safety decision is committed, so it cannot delay a warning about *this* frame — the only cost it
# imposes is on the NEXT frame. What that calls for is a rate limit, not a race the frame always
# loses. Once every couple of seconds is plenty: a person does not stop being who they are between
# frames, and announcements are separately throttled by _FACE_ANNOUNCE_COOLDOWN_S (30 s).
#
# The elapsed-time check is kept, as a real safety valve rather than a permanent veto: a frame that
# is already several hundred milliseconds old is about to be superseded, and spending a JPEG decode
# and an HTTP round trip on it helps nobody.
_FACE_REC_MIN_INTERVAL_S: float = env_float("FACE_REC_MIN_INTERVAL_S", 2.0)
_FACE_REC_MAX_ELAPSED_MS: float = env_float("FACE_REC_MAX_ELAPSED_MS", 450.0)
_face_last_attempt_ts: float = 0.0

async def _recognize_face(frame_jpeg: bytes) -> dict | None:
    """Send the phone's ORIGINAL JPEG bytes to the face recognition sidecar.

    PERF (LATENCY-14): takes encoded bytes, not a decoded array. The previous signature accepted a
    BGR frame, which forced the caller to `cv2.imdecode` a JPEG the detector had already decoded,
    and forced this function to `cv2.imencode` it straight back to JPEG for transport. Measured on
    a real 20 KB phone frame: decode+re-encode+b64 cost P50 4.56 ms / P95 5.46 / P99 6.42, against
    P50 0.05 ms for base64 of the bytes we already hold — 4.5 ms of pure waste per call. The
    re-encode also INFLATED the payload 39% (43,852 -> 26,912 bytes) because it re-compressed at
    OpenCV's default quality rather than the phone's.

    The service decodes a base64 JPEG either way, so this is strictly less work for an identical
    result.

    Returns a dict with keys {state, name, score, intro_text, approved, pid}
    or None on any failure. NEVER raises — caller must not be affected.
    This is advisory: state 'known'/'seen'/'unknown'.
    """
    if not _FACE_REC_ENABLED:
        return None
    try:
        import httpx
        b64 = base64.b64encode(frame_jpeg).decode()
        async with httpx.AsyncClient(timeout=0.5) as client:  # 500ms hard cap
            resp = await client.post(
                f"{_FACE_REC_URL}/recognize",
                json={"frame_b64": b64},
                headers={"Authorization": f"Bearer {ipc_secret}"},
            )
            return resp.json() if resp.status_code == 200 else None
    except Exception:
        return None  # silent failure — advisory feature, never blocks safety path


# FACE-02: the spoken enrolment dialogue. One instance for the process — there is one user, one
# camera and one conversation at a time.
_face_dialogue = face_registration.FaceRegistrationDialogue()

# VOICE-03: one conversational state machine for the process. There is one user, one microphone
# and one conversation at a time, so a module-level instance is the honest shape.
#
# `auto_navigate=False` is PART 4: the assistant introduces itself and WAITS. It used to greet the
# user and start narrating hazards regardless of whether they had engaged with it.
_assistant = assistant_state.AssistantStateMachine(
    auto_navigate=env_bool("AUTO_START_NAVIGATION", False))

# ADMIN-06: one guidance channel for the process. A remote instruction is a REQUEST; local
# perception decides whether the user hears it. See guidance.py for why that inversion is the
# whole design.
_guidance = guidance.GuidanceChannel()

# ADMIN-05: the most recent detections, published for the operator's spatial view and for
# guidance arbitration. Assigned (never mutated in place) on the frame path so a reader can never
# observe a half-built list, and read by paths that must not block perception.
_last_detections: list = []
_last_spatial: dict = {}

# LATENCY-14: state for the off-critical-path face lookup.
_face_inflight: bool = False
_face_annotation: str = ""       # last completed result, read by the frame path for the dashboard


def _face_task_done(fut) -> None:
    """Clear the in-flight guard however the task ended.

    A done-callback rather than a `finally` inside the coroutine because the guard must also be
    released if the task is cancelled at shutdown — otherwise face recognition silently stops for
    the rest of the process and nothing says why.
    """
    global _face_inflight
    _face_inflight = False
    if not fut.cancelled() and fut.exception() is not None:
        logger.debug(f"[FACE_REC] Advisory lookup failed: {fut.exception()!r}")


async def _face_lookup_and_react(frame_jpeg: bytes, manager) -> None:
    """Recognise a face and act on it, entirely OFF the frame path (LATENCY-14).

    Everything here was previously inline in `_process_video_frame_inner`. Nothing in it feeds a
    navigation or safety decision — it produces a dashboard annotation, an optional spoken
    identification, and the enrolment dwell — so none of it belongs in the latency budget of a
    collision warning.
    """
    global _face_annotation, _last_face_name, _last_face_ts

    face_result = await _recognize_face(frame_jpeg)
    if not face_result:
        return

    f_state = face_result.get("state", "unknown")
    f_name = face_result.get("name") or ""
    f_intro = face_result.get("intro_text") or ""
    f_pid = face_result.get("pid") or ""
    now_ts = time.time()
    cooldown_ok = (now_ts - _face_last_announced.get(f_pid, 0.0)) >= _FACE_ANNOUNCE_COOLDOWN_S

    if f_state == "known" and cooldown_ok:
        _face_annotation = (f"Known person nearby: {f_name}. {f_intro}"
                            if f_intro else f"Known person nearby: {f_name}.")
        _face_last_announced[f_pid] = now_ts
        # FACE-04: say it out loud, not only on the dashboard.
        #
        # The identity reached `output_text` — the websocket reply and the caregiver's screen —
        # and stopped there, because SPEECH-01 deliberately severed the spoken sentence from the
        # telemetry string. The result was a feature whose entire point is to tell a blind user
        # who is in front of them, delivered exclusively to a screen they cannot see.
        #
        # INFORMATION, not INTERACTION: a name is advisory. Classed as INTERACTION it would
        # survive a critical hazard's preemption and be spoken AHEAD of a collision warning, and
        # no name is worth that. As INFORMATION a hazard clears it, and its short expiry means a
        # greeting delayed behind two other utterances is dropped rather than arriving after the
        # person has walked past.
        manager.tts_mixer.generate_speech(
            f"{f_name} is approaching." + (f" {f_intro}" if f_intro else ""),
            urgency=1, kind=speech_arbiter.INFORMATION)
    elif f_state == "seen" and cooldown_ok:
        _face_annotation = "You have met this person before."
        if f_pid:
            _face_last_announced[f_pid] = now_ts
        manager.tts_mixer.generate_speech("You have met this person before.",
                                          urgency=1, kind=speech_arbiter.INFORMATION)

    if f_state == "known" and f_name:
        _last_face_name = f_name
        _last_face_ts = now_ts

    # FACE-02: offer to remember an unfamiliar face that stays in view.
    #
    # Enrolment used to require a laptop and an HTTP client, which meant the one person who needed
    # names — the blind user — was the one person who could not add them, and everybody stayed
    # "person" forever. See face_registration.py for why this needs an explicit yes AND a name
    # before anything is written.
    #
    # Fed from completed lookups rather than once per frame, which is also the honest cadence: the
    # dwell counts observations of a face, and a frame on which no lookup ran is not an
    # observation of anything.
    offer = _face_dialogue.note_face(
        face_detected=bool(face_result.get("face_detected")),
        state=f_state,
        frame_jpeg=frame_jpeg,
        # FACE-05: the multi-person pause needs the COUNT. Defaults to 1 rather than 0 when the
        # sidecar predates this field, so an older service degrades to the previous behaviour
        # instead of silently pausing automatic registration forever.
        face_count=int(face_result.get("faces_detected")
                       or (1 if face_result.get("face_detected") else 0)),
    )
    if offer:
        _face_dialogue.pending_pid = f_pid or None
        # VOICE-03: entering a real listening state, not merely speaking a question into the air.
        # `holds_floor` is what makes mic_listener dispatch the "yes" that follows.
        _assistant.ask_registration()
        logger.info("[VOICE_SM] ASK_REGISTRATION -> "
                    f"STATE={_assistant.state} holds_floor={_assistant.holds_floor}")
        # FACE-04: INTERACTION. See generate_speech's `kind` note — as NAVIGATION this question
        # could be silently superseded while the dialogue waited for its answer.
        manager.tts_mixer.generate_speech(offer, urgency=2,
                                          kind=speech_arbiter.INTERACTION)
        logger.info(f"[FACE_REG] Offered to register an unfamiliar face after "
                    f"{face_registration.DWELL_SECONDS:.0f}s in view.")


async def _enrol_face(frame_jpeg: bytes, name: str) -> bool:
    """Enrol `frame_jpeg` as `name` and approve it in one go. Returns success.

    Approval is applied here, immediately, and that is a deliberate departure from the sidecar's
    default posture — /enroll creates a person with `approved=False` precisely so that a face
    cannot silently become someone the system will vouch for by name.

    The gate is not being removed, it is being satisfied: the approval it asks for is a human
    decision, and on this path a human has just made it out loud. The user was asked whether to
    register this person, said yes, and supplied the name themselves. Requiring them to then go to
    a laptop and approve what they just dictated would leave the feature exactly as unusable as it
    was before. A face still never enters the gallery without that spoken consent.
    """
    if not _FACE_REC_ENABLED or not frame_jpeg or not name:
        return False
    try:
        import httpx
        b64 = base64.b64encode(frame_jpeg).decode()
        headers = {"Authorization": f"Bearer {ipc_secret}"}
        # Generous next to _recognize_face's 500 ms cap: this runs from the voice path, not the
        # per-frame path, so it cannot delay a hazard warning, and a failed enrolment costs the
        # user the whole conversation they just had.
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(f"{_FACE_REC_URL}/enroll",
                                     json={"frame_b64": b64, "name": name}, headers=headers)
            if resp.status_code != 200:
                logger.warning(f"[FACE_REG] enroll failed: HTTP {resp.status_code} {resp.text[:120]}")
                return False
            pid = (resp.json() or {}).get("pid")
            if not pid:
                return False
            approved = await client.post(f"{_FACE_REC_URL}/approve/{pid}", json={}, headers=headers)
            if approved.status_code != 200:
                logger.warning(f"[FACE_REG] approve failed: HTTP {approved.status_code}")
                return False
            logger.info(f"[FACE_REG] Registered and approved '{name}' as {pid}.")
            return True
    except Exception as e:
        logger.warning(f"[FACE_REG] enrolment error: {type(e).__name__}: {e}")
        return False

class VisionEngineUnavailable(Exception):
    pass


# LATENCY-03. The laptop-side compute budget: how long _process_video_frame_inner may take from
# receiving JPEG bytes to having an action decided.
#
# Read this before quoting it as an end-to-end figure. The stated system requirement is <50 ms
# glass-to-glass, and on the phone-camera topology that requirement CANNOT be met by anything this
# process does, because the frame is already ~100 ms old when it arrives: `blind app/LATENCY.md`
# measures a median 102-109 ms glass-to-display on a real S23 FE, of which ~33 ms is frame-cadence
# quantisation at 30 fps and ~20 ms is auto-exposure alone. Making this function infinitely fast
# would still leave ~100 ms. See docs/LATENCY_BUDGET.md for what the 50 ms target actually
# requires (higher capture frame rate, locked exposure, and a lower-latency link).
#
# What this budget does control is the part that is ours, and it is enforced two ways: the
# per-stage shedding already in _process_video_frame_inner (enrichment stages are skipped once the
# frame is over budget) and the breach counter published to the dashboard, so a pipeline that has
# quietly stopped meeting it is visible rather than inferred.
# CFG-01: pre-existing, and the same latent trap as the settings added in the 2026-09-01
# passes — `LAP_BUDGET_MS=50  # comment` in a .env would take the orchestrator down at
# import. Routed through env_config with everything else.
LAP_BUDGET_MS = env_float("LAP_BUDGET_MS", 50.0)


# S3: single source of truth for battery state.
# `psutil.sensors_battery()` is a syscall; calling it inside the 30 fps frame handler would add
# latency to the hot path for a value that changes on a scale of minutes. The heartbeat loop
# refreshes it once per cycle and the frame path reads the cache. On a desktop with no battery
# psutil returns None — we surface that as None rather than inventing a percentage, so the
# dashboard can say "mains powered" instead of showing a fictional charge level.
_battery_cache = {"percent": None, "checked": 0.0}


def _battery_percent(refresh: bool = False):
    import time as _time
    if refresh or (_time.time() - _battery_cache["checked"]) > 30.0:
        try:
            info = psutil.sensors_battery()
            _battery_cache["percent"] = round(info.percent, 1) if info else None
        except Exception:
            _battery_cache["percent"] = None
        _battery_cache["checked"] = _time.time()
    return _battery_cache["percent"]


def _battery_reading(phone_source=None):
    """`(percent, source)` — the battery level AND whose battery it is.

    ADMIN-02. `_battery_percent()` above reads psutil, which on this architecture is the LAPTOP in
    the rucksack — a machine that is plugged in as often as not and is not the thing the user is
    holding. The phone reports its own charge in the type-5 device-state packet, and that is the
    number that matters to a caregiver: it says whether the navigation aid is about to switch off.

    Emitting one unlabelled `battery` field for both was quietly wrong in the worst direction. The
    caregiver app shows it directly under "Source: phone GNSS", so a mains-powered laptop at 84%
    reads as a healthy phone while that phone is nearly flat.

    Returns the phone's charge when the phone is BOTH the selected vision source and has actually
    sent a device-state packet; otherwise the laptop's, labelled as such. Consumers that cannot say
    whose battery they are showing should show nothing — see admin_app's Battery row.
    """
    if phone_source is not None:
        state = getattr(phone_source, "device_state", None)
        if state and state.get("battery_pct") is not None:
            return float(state["battery_pct"]), "phone"
    return _battery_percent(), "laptop"

app = FastAPI(title="BLIND Assistant Python Backend")

# BUG-17 fix: CORS allowed only :3000, but vite.config.ts sets no port so the dev server comes
# up on :5173. Every dashboard request was rejected by the browser before it reached a route.
# Both ports are now allowed, and DASHBOARD_ORIGINS permits deployment-specific overrides.
_default_origins = [
    "http://localhost:5173", "http://127.0.0.1:5173",
    "http://localhost:3000", "http://127.0.0.1:3000",
]
_extra_origins = [o.strip() for o in os.environ.get("DASHBOARD_ORIGINS", "").split(",") if o.strip()]

# ADMIN-01: serve the admin panel from this process at /admin.
#
# Deliberately NOT a second Vite app beside ui_dashboard. The panel has to open on a phone, and
# on a phone the practical constraints are: no build step to run, no second port to remember, no
# CORS to configure, and one URL to type. Mounting static files here satisfies all four — the
# panel is same-origin with the WebSocket it consumes, so it inherits the existing
# DASHBOARD_API_KEY auth and adds no new attack surface.
#
# Reachable at http://<this-laptop's-LAN-IP>:8000/admin, because uvicorn already binds 0.0.0.0
# (see run_server.py). The dashboard at :3000 is unaffected.
_ADMIN_PANEL_DIR = os.path.join(BASE_DIR_FOR_ADMIN, "admin_panel")
if os.path.isdir(_ADMIN_PANEL_DIR):
    from fastapi.staticfiles import StaticFiles
    app.mount("/admin", StaticFiles(directory=_ADMIN_PANEL_DIR, html=True), name="admin_panel")
    logger.info(f"Admin panel served at /admin from {_ADMIN_PANEL_DIR}")
else:
    logger.warning(f"Admin panel directory not found at {_ADMIN_PANEL_DIR}; /admin disabled.")

app.add_middleware(
    CORSMiddleware,
    allow_origins=_default_origins + _extra_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

dashboard_bearer = HTTPBearer(auto_error=False)

def verify_api_key(credentials: HTTPAuthorizationCredentials = Security(dashboard_bearer)):
    if not credentials:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Missing Bearer Token")
        
    expected_key = os.environ.get("DASHBOARD_API_KEY")
    if not expected_key:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Server not configured with DASHBOARD_API_KEY")
        
    if credentials.credentials != expected_key:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Could not validate Bearer Token")
    return credentials.credentials

zmq_ctx = zmq.asyncio.Context()

class ConnectionManager:
    def __init__(self):
        self.active_connections: list[WebSocket] = []
        self.vision_backend_name = "unknown"   # UX-04, set by the selection below
        self.agent_orchestrator = AgentOrchestrator()
        self.rag_orchestrator = RAGOrchestrator()
        self.telemetry_connections: list[WebSocket] = []
        # BUG-14 fix: the old guard caught only VisionEngineUnavailable. When the `blind_vision`
        # extension simply was not built, the earlier `try: import blind_vision / except ImportError: pass`
        # left the name unbound, so this line raised NameError — which was NOT caught — and killed
        # module import outright. Any failure to obtain the C++ core must degrade to the loud
        # halt-and-use-cane path, never crash the process.
        try:
            if os.environ.get("DISABLE_CPP_VISION", "False").strip().lower() in ("true", "1", "yes"):
                raise VisionEngineUnavailable("C++ Vision explicitly disabled pending rebuild.")
            # GPU-01: VISION_BACKEND selects the detector.
            #   auto (default) — the C++ core, falling back to the CUDA detector, then the mock.
            #   gpu            — the CUDA detector, even though the C++ core loads fine here.
            #   cpp            — same as auto; explicit for readability in a .env.
            # `gpu` is opt-in rather than the default because the C++ core is not merely a YOLO
            # wrapper: it also owns MOG2 background subtraction, the periodic HOG/Haar full-frame
            # safety scan, the 7-state Kalman filter and the occupancy grid, none of which
            # gpu_detector reproduces. Trading those away for inference speed is a judgement call
            # about a safety device, so it is made deliberately in configuration and not silently
            # by whichever backend happens to initialise first.
            if os.environ.get("VISION_BACKEND", "auto").strip().lower() == "gpu":
                raise VisionEngineUnavailable(
                    "VISION_BACKEND=gpu — using the CUDA detector by explicit configuration.")
            self.c_vision = blind_vision.BlindVisionWrapper()
            self.vision_engine_online = True
            # UX-04: named in every budget-breach log so the active detector is never a guess.
            self.vision_backend_name = "cpp-cpu"
            logger.info("Vision engine online. C++ core loaded (CPU: pip OpenCV has no CUDA).")
        except Exception as e:  # incl. VisionEngineUnavailable, NameError, ImportError
            # VISION_BACKEND=gpu reaches this branch ON PURPOSE — it is how the GPU detector is
            # selected. Logging "Vision engine offline! C++ core unavailable" at ERROR for a
            # configuration the operator deliberately set is a false alarm in the boot log, and
            # this repo has been bitten three times by messages that make unrelated conditions
            # indistinguishable. A real failure still logs at ERROR.
            if isinstance(e, VisionEngineUnavailable) and "VISION_BACKEND=gpu" in str(e):
                logger.info(f"C++ core skipped by configuration: {e}")
            else:
                logger.error(f"Vision engine offline! C++ core unavailable: {type(e).__name__}: {e}")
            self.vision_engine_online = False

            # GPU-01: before degrading to the mock, try the CUDA detector.
            #
            # The mock is not a degraded detector, it is *no* detector — it returns ([], data), so
            # every downstream feature sees an empty scene forever and the system reports "0
            # hazards" whether the street is clear or full of traffic. On this machine that was
            # the live state: blind_vision raises "DLL load failed" because the pip opencv-python
            # wheel has no opencv_world DLL for it to link against, and nothing above this line
            # could tell the difference between that and a genuinely empty frame.
            #
            # gpu_detector runs the same models/yolo11s.onnx on the RTX 3050 via ONNX Runtime and
            # reimplements the C++ kinematics/threat contract (see its module docstring for the
            # line-by-line provenance). It is tried second, not first: when the C++ core is
            # actually built it remains authoritative, because it also owns MOG2, the HOG/Haar
            # safety scan, the Kalman filter and the occupancy grid that this does not reproduce.
            # Set VISION_BACKEND=gpu to prefer this one anyway.
            try:
                from gpu_detector import GpuVisionEngine
                from model_paths import YOLO_ONNX
                self.c_vision = GpuVisionEngine(YOLO_ONNX)
                self.vision_engine_online = True
                self.vision_backend_name = "gpu-cuda" if self.c_vision.on_gpu else "gpu-cpu"
                logger.info(f"Vision engine online via GPU detector "
                            f"(backend={self.vision_backend_name}). "
                            f"Providers: {self.c_vision.providers}")
            except Exception as ge:
                logger.error(f"GPU detector unavailable too ({type(ge).__name__}: {ge}). "
                             f"Falling back to the mock — THE SYSTEM IS BLIND, not seeing an "
                             f"empty scene. Detections will be empty on every frame.")

            class MockBlindVision:
                """BUG-15 fix: the previous mock returned a bare list while every caller does
                `detections, blurred = process_frame(...)`. Unpacking a 0-length list raised
                ValueError, so DISABLE_CPP_VISION=True produced 'C++ Vision Error' on every single
                frame instead of a usable degraded mode. The mock now honours the real 2-tuple
                contract and passes the original frame through untouched."""

                def process_frame(self, data, latency):
                    return ([], data)

            # Only if the GPU fallback above did not take. Assigning unconditionally would
            # clobber a working CUDA detector with the blind mock.
            if not self.vision_engine_online:
                self.vision_backend_name = "mock-blind"
                self.c_vision = MockBlindVision()
        # LATENCY-02/03: the real, measured pipeline numbers. None until the first frame is
        # processed, deliberately — see the heartbeat's use of them for why a placeholder here
        # would be worse than an absent key.
        # MOTION-01: automatic walking/stopping/standing/sitting sensing. Constructed
        # unconditionally — it reports "unknown" with no samples, which is the honest answer on a
        # webcam-only setup with no IMU at all, and means no call site needs a None check.
        self.activity = motion_state.ActivityClassifier()
        self.last_motion_state: dict = {"state": "unknown", "variance": 0.0,
                                        "posture_confidence": "none",
                                        "reason": "no accelerometer samples yet"}
        self.last_measured_latency_ms: "int | None" = None
        self.last_measured_fps: "int | None" = None
        self.latency_budget_breaches = 0
        # LATENCY-05: asynchronous BFT consensus state. `_bft_verdicts` maps an action key to
        # (approved, timestamp); `_bft_inflight` stops the same action being voted on twice
        # concurrently, which at 30 fps would otherwise spawn dozens of 7B generations.
        self._bft_verdicts: dict[str, tuple[bool, float]] = {}
        self._bft_inflight: set[str] = set()
        self._bft_last_dispatch: float = 0.0
        self._bft_tasks: set = set()   # strong refs to in-flight votes; see _bft_consult
        # LATENCY-10: the CoT logger gets its own single worker for the same reason the BFT vote
        # does - an LLM generation must never occupy a slot the frame path is waiting on.
        # LATENCY-11: the frame path gets its OWN single thread, off the default pool.
        #
        # The detector call was `run_in_executor(None, ...)` — Python's shared default executor,
        # which is also where `/api/describe`, `/api/answer` and the per-frame VQA path run their
        # LLaVA generations. Those take seconds. When any are in flight the detector call does not
        # run late, it does not run AT ALL until a worker frees up, and the frame it was given
        # keeps ageing while it waits.
        #
        # The numbers say this plainly. Called directly, on a real 640x480 phone JPEG and this
        # RTX 3050: JPEG decode 1.3 ms, YOLO11s 10.9 ms, Depth Anything V2 13.4 ms, whole
        # `process_frame` 29.5 ms median — 34 fps of headroom. The same work measured inside the
        # running pipeline reported a `perception` stage of 93-412 ms, median 248. The algorithm
        # was never the problem; queueing for a thread was.
        #
        # max_workers=1 is not a limitation here, it is correct: `process_frame` drives a single
        # ONNX Runtime session, and concurrent calls into one session serialise internally anyway
        # while adding contention. One dedicated thread means exactly one frame is ever in flight,
        # and nothing an operator or an LLM does can take that thread away.
        #
        # This is the fourth instance of one pattern (LATENCY-05 blocking, -09 competing, -10
        # unbounded CoT dispatch, now -11 pool sharing): expensive optional work landing on the
        # pool the safety path depends on.
        self._vision_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="vision-frame")

        self._cot_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="rag-cot")
        self._cot_inflight = False
        self._cot_last_at = 0.0
        # LATENCY-09: votes run here, never on the default pool the detector uses. One worker, so
        # two 7B generations can never overlap. `thread_name_prefix` makes it obvious in a stack
        # dump which thread is sitting in llama.cpp.
        self._bft_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="bft-vote")
        # LATENCY-06: last set of visual cues written to episodic memory, so an unchanged scene is
        # not re-embedded every frame.
        self._last_scene_signature: tuple = ()
        self._last_scene_write_at: float = 0.0
        # MOCK-01: the most recent REAL visual cues, and when they were seen. Kept so the
        # "describe what you see" voice query has an actual scene to describe — it used to be
        # answered from a hardcoded list. Empty means the camera has produced nothing yet, and
        # that is answered as such rather than filled in.
        self.last_visual_cues: list = []
        self.last_visual_cues_ts: float = 0.0
        self.cognitive_vision = CognitiveVisionEngine()
        self.routing_engine = RoutingEngine()
        self.adl_monitor = ADLMonitor()
        self.xai = ExplainableAI()
        self.audio_processor = AudioProcessor()
        self.tts_mixer = TTSMixer()
        self.ood_detector = OODDataShiftDetector()

        # =====================================================================
        # Blueprint Part 2 wiring: the algorithmic tiers that live in Python.
        # All are cheap to construct; the expensive per-frame work is cadence-gated
        # in _process_video_frame_inner so the 30 fps hot path stays inside budget.
        # =====================================================================
        self.indic_adapter = perception.IndicClassAdapter()              # Feature 21
        self.peripheral = perception.PeripheralVisionOverride()          # Feature 22
        self.door_tracker = perception.DoorHingeTracker()                # Feature 38
        self.lens = perception.LensDistortionCorrector()                 # Feature 40
        self.shadow_evaluator = ShadowEvaluatorAgent()                   # Feature 92
        self.social_agent = SocialDynamicsAgent()                        # Feature 93
        self.hitl_agent = SymbioticHITLAgent()                           # Feature 95
        self.planner = TemporalPlanningAgent()                           # Feature 96
        self.devils_advocate = DevilsAdvocateAgent()                     # Feature 97
        self.uncertainty = EpistemicUncertaintyQuantifier()              # Feature 103
        self.activation_watchdog = ActivationWatchdog()                  # Feature 104
        self.drift_monitor = GeographicDriftMonitor()                    # Feature 109
        self.load_monitor = CognitiveLoadMonitor()                       # Feature 115
        self.independence_mode = RoutingEngine.IndependenceMode()        # Feature 113 (S6)
        # Deep-scan fix: should_speak() (CognitiveLoadMonitor, Feature 115) gates WHETHER a
        # message is important enough to interrupt for given the current scene chaos — it does
        # not gate repetition. minimum_urgency() returns 1 even at zero cognitive load, and
        # generate_speech's per-frame call had no dedup at all, so a calm, unchanging scene would
        # queue an unchanged utterance on every single qualifying frame. TTSMixer's speech queue
        # (audio.py) is bounded (maxsize=32) and non-blocking, so in practice this meant either a
        # fast-filling queue of near-duplicate stale text or — once the queue was full — silent
        # drops, neither of which is "the system speaks to you sensibly." These two fields let the
        # per-frame speech call skip re-queueing text that hasn't materially changed since the
        # last time it was actually spoken.
        self._last_spoken_text: str = ""
        self._last_spoken_ts: float = 0.0

        # PHONE BRIDGE: the single seam every camera frame enters through, so the Android phone
        # is a surrogate for the C++ rig rather than a third parallel vision path (AR-01).
        self.vision_sources = VisionSourceManager.from_env()
        exclusivity_warning = self.vision_sources.check_exclusive()
        if exclusivity_warning:
            logger.warning(exclusivity_warning)
        logger.info(f"Vision source selected: {self.vision_sources.active}")

        # Frame age is an input, not a diagnostic: at ~105 ms median phone latency and 1.4 m/s
        # walking speed, an un-aged detection reports every obstacle ~15 cm further away than it
        # is. Carried per frame and used to forward-predict tracks before the Julia TTC call.
        self.last_frame_age_s = 0.0
        self.last_frame_capture_ns = 0
        # ADMIN-05: the phone's fused rotation vector for the most recent frame, or None. Never
        # defaulted — an invented heading rotates the operator's whole scene.
        self.last_frame_rotation_q = None
        self.last_head_yaw_delta_deg = 0.0

        # Frame counter driving the cadence gate, plus the previous frame the optical-flow
        # crowd engine (Feature 30) needs.
        self._frame_index = 0
        self._prev_gray = None
        self._last_crowd_advice = ""
        self._last_cognitive_load = 0.0

        # Semantic VQA Triggers
        self.vqa_mode = None  # Can be "MEDICATION" or "CURRENCY"
        self.expected_medication = ""
        self.assistance_paused = False
        self.preferred_language = "en"
        self.user_is_speaking = False

        # GAP-5: live sensor state fed by the UDP bridges (see UDPProtocol.datagram_received).
        self.last_gps_fix: dict = {}
        self.last_gps_nmea: str = ""
        self._imu_window: list[float] = []
        self._last_fall_alert = 0.0

        # BUG-44 fix: real-frame confidence, kept current by _process_video_frame_inner on every
        # frame the pybind /ws/stream path actually processes. rust_heartbeat_loop reads this
        # directly so the Rust governance heartbeat has a live number to send even when nothing is
        # publishing to the dev-only :5554 mock feed. 0.95 mirrors Rust's own TelemetryState
        # default, so behaviour is unchanged until the first real frame lands.
        self.last_ai_confidence: float = 0.95

        # Deep-scan fix: same pattern as last_ai_confidence above, for Rust's Feature 106 OOD
        # Data Shift Detector. sanity::detect_ood_shift on the Rust side existed and was unit-
        # testable, but main.rs's poll loop only ever called it with a hardcoded literal array
        # and a hardcoded "50.0 simulated dark tunnel" reading — never real telemetry — even
        # though SymbioticHITLAgent.frame_stats() already computes real mean_brightness from
        # every frame a few lines below. 128.0 is a neutral mid-gray default, matching the
        # fallback already used in agents.py's own frame_stats.get("mean_brightness", 128.0).
        self.last_mean_brightness: float = 128.0

        # Phase 5: Hardware Bridges
        try:
            from bridges.lidar_bridge import LidarBridge
            from bridges.eeg_bridge import EEGBridge
            self.lidar = LidarBridge()
            self.lidar.connect()
            self.eeg = EEGBridge()
            self.eeg.connect()
        except ImportError:
            self.lidar = None
            self.eeg = None

    def ingest_imu_sample(self, accel: dict) -> None:
        """GAP-6: free-fall / impact detection from the MPU6050 bridge.

        The IMU bridge existed and published at 20 Hz, but nothing consumed it, so the single most
        reliable signal that a blind user has actually fallen was unused while the system relied on
        an audio RMS heuristic. Classic two-phase detector: a free-fall window (near-0 g) followed
        within ~1s by a high-g impact.
        """
        import time
        try:
            mag = math.sqrt(
                float(accel.get("x", 0.0)) ** 2
                + float(accel.get("y", 0.0)) ** 2
                + float(accel.get("z", 0.0)) ** 2
            )
        except (TypeError, ValueError):
            return

        self._imu_window.append(mag)
        if len(self._imu_window) > 40:  # ~2s at 20 Hz
            self._imu_window.pop(0)

        FREE_FALL_G = 3.0     # m/s^2 — sensor in free fall reads near zero
        IMPACT_G = 25.0       # m/s^2 — roughly 2.5 g
        now = time.time()

        if mag > IMPACT_G and any(v < FREE_FALL_G for v in self._imu_window[:-1]):
            if now - self._last_fall_alert < 20.0:
                return  # debounce: one alert per event, not per sample
            self._last_fall_alert = now
            logger.warning(f"[IMU] Fall signature detected (peak {mag:.1f} m/s^2). Escalating.")
            self.tts_mixer.play_spatial_audio(
                "Possible fall detected. Are you alright? Say 'I am okay' to cancel the emergency call.",
                urgency=5,
            )
            self.xai.log_reasoning(
                "Fall detected",
                f"IMU free-fall followed by {mag:.1f} m/s^2 impact.",
            )
            self._imu_window.clear()

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        print("Client connected for streaming.")

    def disconnect(self, websocket: WebSocket):
        # Deep-scan fix: disconnect_telemetry (just below) already guards with `if websocket in
        # ...` — this one didn't, so a second call for the same socket (e.g. a future call site,
        # or an exception path that reaches cleanup twice) raised ValueError: list.remove(x): x
        # not in list instead of being a harmless no-op.
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        print("Client disconnected.")

    async def connect_telemetry(self, websocket: WebSocket):
        await websocket.accept()
        self.telemetry_connections.append(websocket)
        # Replay recent system-log history so the dashboard's log panel isn't empty on load —
        # otherwise a client only ever sees lines logged *after* it happened to connect.
        for entry in system_log_hub.recent():
            try:
                await websocket.send_text(json.dumps(entry))
            except Exception:
                break  # connection died mid-replay; the normal disconnect path handles cleanup

    def disconnect_telemetry(self, websocket: WebSocket):
        if websocket in self.telemetry_connections:
            self.telemetry_connections.remove(websocket)

    async def broadcast_telemetry(self, message: str):
        for connection in self.telemetry_connections:
            try:
                await connection.send_text(message)
            except Exception as e:
                logger.error(f"Telemetry broadcast failed: {e}")

    async def broadcast_frame(self, jpeg_bytes: bytes):
        """VIDEO-06. Send the camera frame as a BINARY WebSocket message, not as base64 inside a
        JSON envelope.

        The old path did `base64.b64encode(...)` then `json.dumps({...})` then, in the browser,
        `JSON.parse` on a multi-hundred-kilobyte string and a `data:` URI assignment — per frame,
        thirty times a second. Three costs, all of which the operator experiences as "the video is
        bad" rather than as "the transport is slow":

        1. **+33% bytes on the wire.** Base64 is a 4:3 expansion. On the shared telemetry socket
           that is a third of the video bandwidth spent encoding binary data as text.
        2. **A full copy per frame on each side**, plus JSON escaping of a string that is already
           pure payload.
        3. **Head-of-line blocking against the JSON telemetry** that shares this socket. A large
           text frame queued ahead of a governance alert delays the alert.

        Binary frames cost none of that: the browser gets a Blob it can hand straight to
        `URL.createObjectURL`, with no parse and no re-encode. Text messages on the same socket
        are unaffected, so every existing JSON consumer keeps working untouched — the dashboard
        distinguishes the two by `typeof event.data`.

        A dead socket is dropped from the list here rather than only logged: a broadcast that
        raises for every frame for the rest of the process lifetime is the exact leak the
        /ws/stream handler's own `finally` was written to stop.
        """
        dead = []
        for connection in self.telemetry_connections:
            try:
                await connection.send_bytes(jpeg_bytes)
            except Exception as e:
                logger.error(f"Frame broadcast failed: {e}")
                dead.append(connection)
        for connection in dead:
            self.disconnect_telemetry(connection)

    def phone_source(self):
        """The phone bridge source, but only when it is the SELECTED one.

        Deliberately not "whichever phone source object exists": consuming the phone's device
        state or GPS while the webcam is the active vision path would mix two devices' sensors
        into one situational picture, which is the same AR-01 mistake in a different stream.
        """
        source = self.vision_sources.current()
        return source if getattr(source, "name", None) == "phone_bridge" else None

    def _clock_offset_ns(self) -> int:
        """Device-to-host clock offset for the active source; 0 when the two share a clock."""
        source = self.phone_source()
        clock = getattr(source, "clock", None)
        return clock.offset_ns if clock is not None else 0

    def update_motion_state(self) -> dict:
        """Drain the phone's accelerometer into the classifier and re-evaluate.

        Called from the frame path (so the state is never staler than one frame) and from the Rust
        heartbeat (so governance still gets a fresh variance when no frames are arriving, which is
        precisely when the user is most likely to be sitting still). Cheap: the classify() cost is
        a few hundred float operations over a 3 s window.
        """
        source = self.phone_source()
        if source is not None:
            samples = source.drain_accel_samples()
            if samples:
                self.activity.add_samples(samples)
            baro = getattr(source, "last_baro", None)
            pressure = baro.get("pressure_hpa") if baro else None
        else:
            pressure = None
        self.last_motion_state = self.activity.classify(pressure_hpa=pressure)
        return self.last_motion_state

    def poll_phone_streams(self) -> int:
        """Drain the phone's non-frame packets (IMU, GPS, barometer, audio, device state).

        Frames and trajectories arrive on separate sockets because they need opposite queueing:
        frames conflate to the newest, trajectories must not drop samples. This is the trajectory
        half, called once per frame so head pose and device state stay current without a thread.
        """
        source = self.phone_source()
        if source is None:
            return 0
        handled = source.poll_streams()

        # DEPTH-01: hand the camera's REAL intrinsics to the GPU detector as soon as the session
        # header has delivered them.
        #
        # `gpu_detector` otherwise falls back to SafetyConstants.h's 520 px, which on this handset
        # is ~15% off (the S23 FE rescales to fx 450.76 at 640x480) and biases every depth
        # OUTWARDS — the direction that makes a close hazard look far enough away to ignore.
        # Done here rather than at construction because intrinsics arrive with the session header,
        # which is a packet, not a startup fact: the detector is built before any phone has
        # connected, and a phone can reconnect mid-session with a different output resolution.
        # `set_intrinsics` is idempotent and logs only on change, so calling it per frame is free.
        if hasattr(self.c_vision, "set_intrinsics"):
            intr = source.intrinsics          # a @property, not a method
            if intr is not None:
                # `_intrinsics_from_header` already prefers the header's `intrinsics_output`, which
                # applies the device's own centre-crop-then-scale model — so what comes back is
                # ALREADY at the configured output resolution. Rescaling it again here would be
                # the "rescale by hand" mistake that section explicitly warns against, and would
                # square the scale factor. Only rescale in the genuinely different case: the frame
                # we are decoding is not the resolution the intrinsics describe.
                frame_w = getattr(self.c_vision, "_frame_w", 0)
                frame_h = getattr(self.c_vision, "_frame_h", 0)
                if frame_w and frame_h and (frame_w != intr.width or frame_h != intr.height):
                    intr = intr.rescaled_to(frame_w, frame_h)
                self.c_vision.set_intrinsics(intr.fx, intr.fy, intr.cx,
                                             frame_w or intr.width)

        # The phone's own GNSS joins the same `last_gps_fix` the NMEA bridge feeds, in the same
        # shape. It is a 3-5 m consumer fix and says so — `gps_telemetry()` stamps
        # `is_rtk_fixed: False` and drops any component the phone reported as NaN rather than
        # zeroing it, so an indoor fix with no bearing cannot read as "heading due north".
        fix = source.gps_telemetry()
        if fix:
            self.last_gps_fix = fix
        return handled

    # ---------------------------------------------------------------------------------------
    # LATENCY-05: asynchronous Byzantine-consensus auditing. See the call site in
    # _process_video_frame_inner for why the vote must not block the frame path.
    # ---------------------------------------------------------------------------------------
    _BFT_CACHE_TTL_S = 20.0     # how long a verdict stays valid for an identical action
    _BFT_MIN_INTERVAL_S = 2.0   # floor between dispatches, so a stream of new actions cannot
                                # queue votes faster than llama.cpp can retire them

    @staticmethod
    def _bft_key(action: str) -> str:
        """Collapse an action string to what the vote actually judges.

        The proposed action accumulates per-frame decoration — Julia's `[TTC=1.3s, Lethality=…]`
        note, drift warnings, the social cue — so raw strings almost never repeat and a naive
        cache would never hit. Everything after the first `|` is annotation appended by later
        stages, and the leading clause is the manoeuvre being voted on.
        """
        return action.split("|", 1)[0].strip().lower()

    def _bft_consult(self, action: str) -> "bool | None":
        """Return a cached verdict if one exists, else schedule the vote and return None.

        None means "no consensus yet" and the caller proceeds on the Shadow Evaluator's rigid
        approval — which has already run and already fails closed. Only an explicit False halts.
        """
        key = self._bft_key(action)
        now = time.time()

        cached = self._bft_verdicts.get(key)
        if cached is not None and now - cached[1] < self._BFT_CACHE_TTL_S:
            return cached[0]

        if key in self._bft_inflight:
            return None
        if now - self._bft_last_dispatch < self._BFT_MIN_INTERVAL_S:
            return None

        self._bft_inflight.add(key)
        self._bft_last_dispatch = now

        async def _vote():
            try:
                loop = asyncio.get_running_loop()
                # LATENCY-09: a DEDICATED single-thread executor, not the default pool.
                #
                # The frame path's own detector call is `run_in_executor(None, ...)`, i.e. the
                # default pool. Submitting a multi-second llama.cpp generation to that same pool
                # puts the two in contention for its workers, and because a vote occupies a worker
                # for seconds it can queue frames behind it — reintroducing, in a subtler form,
                # exactly the head-of-line blocking that making this asynchronous was meant to
                # remove. One dedicated thread also serialises votes by construction, which is the
                # behaviour we want anyway: never two 7B generations at once.
                approved = await loop.run_in_executor(
                    self._bft_executor, self.agent_orchestrator.multi_prompt_consistency_agent,
                    action)
                self._bft_verdicts[key] = (bool(approved), time.time())
                if not approved:
                    logger.warning(f"[BFT] Consensus REJECTED '{key}'. Halting on subsequent "
                                   f"frames proposing this action.")
            except Exception as e:
                # Deliberately does NOT cache a verdict on failure: an infrastructure fault must
                # not be recorded as a safety opinion in either direction. The next frame retries.
                logger.error(f"[BFT] Consensus vote failed for '{key}': {type(e).__name__}: {e}")
            finally:
                self._bft_inflight.discard(key)
                # Unbounded growth would be a slow leak over a long walk; the cache only needs to
                # cover the handful of manoeuvres currently in play.
                if len(self._bft_verdicts) > 64:
                    cutoff = time.time() - self._BFT_CACHE_TTL_S
                    for k, (_, ts) in list(self._bft_verdicts.items()):
                        if ts < cutoff:
                            self._bft_verdicts.pop(k, None)

        # asyncio only holds a WEAK reference to a running task. A bare `create_task(...)` whose
        # result nobody keeps can be garbage-collected mid-await, which would cancel the vote
        # silently and leave its key stuck in `_bft_inflight` forever — after which that action
        # could never be voted on again. Keep a strong reference until it completes.
        task = asyncio.create_task(_vote())
        self._bft_tasks.add(task)
        task.add_done_callback(self._bft_tasks.discard)
        return None

    async def process_video_frame(self, data: bytes, capture_ns: int | None = None) -> tuple[str, bytes, dict]:
        """SC-07 hardening: wraps the pipeline so that any unhandled fault degrades to an
        explicit spoken halt instead of tearing down the WebSocket. Previously a single
        exception anywhere below (see BUG-10/BUG-11/BUG-16) propagated out of the frame
        handler and disconnected the user mid-walk with no audible explanation.

        PHONE BRIDGE: `capture_ns` is the DEVICE-clock instant the frame was captured, in the
        same domain as Android's elapsedRealtimeNanos. It is optional so existing callers keep
        working, but a source that has a real timestamp must pass it — re-stamping on arrival
        folds network jitter into the sensor record and breaks IMU-to-frame association.
        """
        try:
            return await self._process_video_frame_inner(data, capture_ns)
        except Exception as e:
            # SC-07 deliberately swallows this so a fault degrades to a spoken halt instead of
            # tearing down the WebSocket. It logged only the message, though, and one line of
            # `TypeError: float() argument must be ... not 'tuple'` from a 700-line pipeline is
            # not a diagnosis — it cost a live debugging session to locate. The traceback costs
            # nothing on a path that is already exceptional.
            logger.error(f"Frame pipeline fault: {type(e).__name__}: {e}", exc_info=True)
            self.tts_mixer.play_spatial_audio(
                "System fault. Guidance degraded. Please stop and rely on your white cane.",
                urgency=5,
            )
            return (f"PIPELINE FAULT: {type(e).__name__}", data, {
                "type": "telemetry",
                "data": {"pipeline_fault": True, "detail": f"{type(e).__name__}: {e}"},
            })

    async def _process_video_frame_inner(self, data: bytes,
                                         capture_ns: int | None = None) -> tuple[str, bytes, dict]:
        import time
        # LATENCY-07: this function both reads and updates the Julia circuit-breaker counters from the
        # inline critical-TTC dispatch below, so they must be module globals here rather than new
        # function locals — without this the `+= 1` would raise UnboundLocalError on the first
        # Julia timeout, turning a degraded physics tier into a dead frame pipeline.
        global _julia_consecutive_failures, _julia_breaker_opened_at
        start_time = time.time()
        # Latency-budget fix: per-stage breakdown, not just the final total. The `latency` field
        # already in the telemetry dict below only ever said HOW long a frame took, never WHERE
        # the time went — which is exactly the information "aggressively optimize" needs and
        # exactly what this pipeline had no way to show before now.
        _stage_times_ms = {}

        # PHONE BRIDGE §3: a detection describes the world one stride ago. Measure how far ago,
        # here, once, from the device timestamp — never from arrival order.
        if capture_ns:
            self.last_frame_capture_ns = capture_ns
            # BUG-49: `capture_ns` is in the phone's `elapsedRealtimeNanos` epoch, which counts
            # from *its* boot. Subtracting it from this host's monotonic clock subtracts two
            # unrelated origins — the result was hours wrong in whichever direction the two
            # machines happened to have booted, so this clamped to 0.0 (silently disabling the
            # forward prediction below) or extrapolated every track to infinity. The offset is
            # estimated by the source from the freshest packet the link has delivered; a source
            # without one reports 0 and behaves exactly as before.
            self.last_frame_age_s = max(
                0.0, (vision_source.now_ns() - capture_ns - self._clock_offset_ns()) / 1e9)
        else:
            # No device clock (local webcam): capture and receipt are the same instant.
            self.last_frame_capture_ns = vision_source.now_ns()
            self.last_frame_age_s = 0.0
        frame_age_s = self.last_frame_age_s

        # Drain the phone's trajectory streams before reasoning about this frame, so the head pose
        # used for the spatial cue below and the device state sent to governance are current rather
        # than one frame behind. Bounded and non-blocking — the whole reason the receiver is a
        # separate process is that this loop must never apply backpressure to capture.
        self.poll_phone_streams()
        # MOTION-01: must come after the drain above, which is what delivers the accel samples.
        self.update_motion_state()
        # =========================================================================
        # 1. TIER 4: C++ FAST-REFLEX VISION (120 FPS Zero-Latency)
        # =========================================================================
        # Deep-scan fix: this used to catch its own exception and return early with a bare
        # (f"C++ Vision Error: {e}", data, {}) — bypassing the SC-07 handler above entirely.
        # That meant three things went wrong at once for a failure in the single most
        # safety-critical tier (the 120fps fast-reflex layer): (1) no spoken warning at all —
        # unlike every other fault in this pipeline, the user got silence, not even the raw
        # exception text, since only the *websocket* result string carried it and nothing calls
        # play_spatial_audio here; (2) telemetry_dict came back `{}`, which is falsy, so
        # websocket_endpoint's `if telemetry_dict:` guard meant the caregiver dashboard was never
        # told a fault happened either; (3) cpp_detections never got set, so if any later code
        # path had referenced it before assignment this would have compounded into a second,
        # more confusing failure. Letting it propagate to SC-07's handler above means a fast-
        # reflex-tier failure gets treated exactly as seriously as it is: full degraded-halt
        # announcement, real telemetry, cane guidance — not silently treated as "zero obstacles
        # detected," which is the one reading of an empty result this tier must never produce.
        loop = asyncio.get_running_loop()
        # LATENCY-11: `self._vision_executor`, never `None`. See its construction for the
        # measurements — the detector itself is 29.5 ms; sharing the default pool with LLaVA is
        # what turned that into a median of 248.
        cpp_detections, blurred_bytes = await loop.run_in_executor(
            self._vision_executor, self.c_vision.process_frame, data, 0.033)
        _stage_times_ms["perception"] = round((time.time() - start_time) * 1000, 1)
            
        dl_hazards = []
        vqa_response = ""
        self._frame_index += 1

        # Decode once and share. Every Python-side perception feature below needs pixels, and
        # decoding the same JPEG three times was the obvious way for this to get slow.
        frame = None
        try:
            frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        except Exception as e:
            logger.warning(f"[Perception] Frame decode failed: {type(e).__name__}: {e}")

        # =========================================================================
        # 1b. FEATURE 22: SUB-MILLISECOND PERIPHERAL VISION OVERRIDE
        # Runs *before* anything else and on every frame — that is the entire point of a
        # reflex. It does not classify; it interrupts. Its own refractory period stops it
        # firing continuously, so it is safe to speak at urgency 5 without a cooldown here.
        # =========================================================================
        peripheral_alert = ""
        if frame is not None:
            reflex = self.peripheral.check(frame)
            if reflex["triggered"]:
                peripheral_alert = f"MOVEMENT {reflex['side'].upper()}. STOP."
                dl_hazards.append(peripheral_alert)
                self.xai.log_reasoning(
                    "Peripheral reflex fired",
                    f"{reflex['intensity']:.0%} of the {reflex['side']} edge changed in one frame "
                    f"({reflex['latency_ms']:.2f} ms check).",
                )

        # =========================================================================
        # 2. TIER 7: PYTHON SLOW-COGNITIVE VLM (Triggered ON-DEMAND only)
        # =========================================================================
        if self.vqa_mode and frame is not None:
            loop = asyncio.get_running_loop()
            if self.vqa_mode == "MEDICATION":
                vqa_response = await loop.run_in_executor(
                    None, 
                    self.cognitive_vision.analyze_medication_integrity, 
                    frame, 
                    self.expected_medication
                )
            elif self.vqa_mode == "CURRENCY":
                vqa_response = await loop.run_in_executor(
                    None, 
                    self.cognitive_vision.authenticate_currency, 
                    frame
                )
                
            # Reset after one cognitive analysis to free up the CPU
            self.vqa_mode = None
            dl_hazards.append(vqa_response)
            
        # =========================================================================
        # 2b. FEATURE 21: INDIC-YOLO TAXONOMY ADAPTATION
        # Rewrites COCO classes into the local vehicle taxonomy before anything downstream
        # reasons about mass or erratism. Must happen before the Julia dispatch below, which
        # reads `mass` — an autorickshaw sent as a 1200 kg 'car' produces a lethality index
        # that is wrong by a factor of two.
        # =========================================================================
        cpp_detections = self.indic_adapter.adapt(cpp_detections)

        # =========================================================================
        # PHONE BRIDGE §3: FORWARD-PREDICT DETECTIONS TO PRESENT TIME
        # "The single highest-impact change in this document." A detection describes the world
        # `frame_age_s` ago. Left uncorrected the error is not random, it is directional: depth
        # shrinks as an object approaches, so a stale depth always reports the hazard FURTHER
        # AWAY than it is — the one direction a safety system must not err in. At the phone
        # bridge's ~105 ms median (160 ms p99) and a 1.4 m/s closing speed that is 15–22 cm.
        #
        # Applied before anything reads depth: the Julia TTC dispatch, the chair finder, and the
        # hazard thresholds all consume `depth_m`. `frame_timestamp_ns` rides along to Julia so
        # the physics tier knows the age of what it is reasoning about.
        # =========================================================================
        if frame_age_s > 0.005:
            for det in cpp_detections:
                depth = det.get("depth_m") or det.get("distance")
                if depth is None:
                    continue
                vel_raw = det.get("velocity")
                if isinstance(vel_raw, (list, tuple)) and len(vel_raw) >= 3:
                    vz = float(vel_raw[2])
                elif isinstance(vel_raw, (int, float)):
                    vz = float(vel_raw)
                else:
                    continue
                predicted = forward_predict((float(depth),), (vz,), frame_age_s)[0]
                det["depth_m_measured"] = float(depth)
                det["depth_m"] = max(0.0, predicted)
                det["forward_predicted_s"] = round(frame_age_s, 4)

        # =========================================================================
        # 2c. FEATURE 103 / 104: DOUBT AND ATTENTION CHECKS
        # Epistemic uncertainty tracks each track's confidence over time; the activation
        # watchdog checks the box actually contains structure. A detection that fails both is
        # the classic shadow false-positive, and suppressing it here is cheaper than letting it
        # reach the voice channel and teach the user to ignore warnings.
        # =========================================================================
        uncertainty_advice = ""
        for det in cpp_detections:
            track_id = det.get("track_id") or det.get("id")
            if track_id is None:
                continue
            doubt = self.uncertainty.observe(track_id, float(det.get("confidence", 0.9)))
            det["doubt"] = doubt["doubt"]
            if not doubt["confident"] and doubt["advice"]:
                uncertainty_advice = doubt["advice"]

        if frame is not None and self._frame_index % 5 == 0:
            for det in cpp_detections:
                bbox = (det.get("x", 0), det.get("y", 0), det.get("width", 0), det.get("height", 0))
                if bbox[2] <= 0 or bbox[3] <= 0:
                    continue
                attention = self.activation_watchdog.check(frame, bbox)
                det["attending"] = attention["attending"]
                if not attention["attending"]:
                    logger.info(f"[Watchdog] {det.get('label')} — {attention['note']}")

        # =========================================================================
        # 3. ROUTING & AUDIO AGENTIC LOGIC
        # =========================================================================
        # Append Fast-Reflex hazards (Overhangs, Potholes) detected by C++
        for det in cpp_detections:
            label = det.get("label", "")
            if "Overhang" in label or "Negative Obstacle" in label:
                dl_hazards.append(label)

        # =========================================================================
        # 3b. CADENCE-GATED PERCEPTION (Features 30, 38, 42, 43)
        # These are full-frame classical CV passes costing a few milliseconds each. Running
        # them every frame would blow the 33 ms budget for no benefit — a wet floor does not
        # dry in 200 ms — so each runs on its own phase of a 6-frame cycle and its most recent
        # verdict is carried forward.
        # =========================================================================
        if frame is not None:
            phase = self._frame_index % 6
            try:
                if phase == 0:
                    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    if self._prev_gray is not None:
                        crowd = perception.crowd_fluidity(self._prev_gray, gray)  # Feature 30
                        if crowd["magnitude"] > 0.35:
                            self._last_crowd_advice = crowd["advice"]
                        else:
                            self._last_crowd_advice = ""
                    self._prev_gray = gray
                elif phase == 2:
                    wet = perception.detect_wet_floor(frame)                       # Feature 43
                    if wet["wet"]:
                        dl_hazards.append(wet["warning"])
                elif phase == 3:
                    paving = perception.detect_tactile_paving(frame)               # Feature 42
                    if paving["found"]:
                        dl_hazards.append(paving["instruction"])
                elif phase == 4:
                    door = self.door_tracker.update(frame)                         # Feature 38
                    if door.get("warning"):
                        dl_hazards.append(door["warning"])
            except Exception as e:
                # A perception pass must never take the frame handler down; it is an
                # enhancement over the C++ core, not a dependency of it.
                logger.warning(f"[Perception] Pass {self._frame_index % 6} failed: "
                               f"{type(e).__name__}: {e}")

        if self._last_crowd_advice:
            dl_hazards.append(self._last_crowd_advice)

        # =========================================================================
        # 3c. FEATURE 95: SYMBIOTIC HUMAN-IN-THE-LOOP
        # If the camera cannot see, ask the user for the one physical fix that restores it,
        # rather than silently degrading. Rate-limited inside the agent.
        # =========================================================================
        hitl_request = ""
        if frame is not None and self._frame_index % 15 == 0:
            _stats = SymbioticHITLAgent.frame_stats(frame)
            self.last_mean_brightness = _stats["mean_brightness"]
            hitl_request = self.hitl_agent.assess(_stats)
            if hitl_request:
                dl_hazards.append(hitl_request)

        # Phase 5: LiDAR bridge
        if self.lidar:
            lidar_data = self.lidar.read_point_cloud()
            if lidar_data and lidar_data["closest_obstacle_m"] < 1.0:
                dl_hazards.append(f"LiDAR Obstacle {lidar_data['closest_obstacle_m']}m ahead")

        visual_cues = [obj["label"] for obj in cpp_detections] + dl_hazards
        
        # Temporal consistency veto: ensure objects aren't hallucinating teleportation
        visual_cues = self.rag_orchestrator.temporal_consistency_monitor(visual_cues)
        # MOCK-01: publish them for the voice path. See last_visual_cues.
        self.last_visual_cues = list(visual_cues)
        self.last_visual_cues_ts = time.time()
        
        # Phase 2: Wire GPS location dynamically.
        # GAP-5 fix: precedence is now live UDP bridge > file > static fallback. Previously only the
        # file was consulted, and nothing in the repo writes it, so position was permanently pinned
        # to the hardcoded venue coordinate below regardless of the attached GPS receiver.
        current_loc_raw = "$GNGGA,123519,2014.8680,N,08548.0660,E,4,08,0.9,545.4,M,46.9,M,,*47"  # Fallback (ITER Venue)
        if self.last_gps_nmea:
            current_loc_raw = self.last_gps_nmea
        else:
            gps_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gps_feed.nmea")
            if os.path.exists(gps_path):
                with open(gps_path, "r") as f:
                    content = f.read().strip()
                    if content:
                        current_loc_raw = content
                    
        current_loc_string = "Indoor Hallway"
        gps_data = self.routing_engine.parse_rtk_gps_nmea(current_loc_raw)
        if gps_data:
            current_loc_string = f"GPS Location (Lat: {gps_data.get('latitude', 0.0):.4f}, Lon: {gps_data.get('longitude', 0.0):.4f})"
                    
        # LATENCY-06: cadence-gate the episodic-memory write, and skip it when the scene has not
        # changed.
        #
        # `process_scene` hands its work to a daemon thread (rag.py:732) so it never blocked this
        # function directly — but it started a NEW thread on every frame. At 30 fps that is thirty
        # threads a second, each computing an embedding, writing to Chroma, running
        # `_enforce_capacity` over a 1000-document collection and then a proactive RAG query. None
        # of that is free: it is CPU and GIL contention with the very loop whose frame budget this
        # file spends 3000 lines defending, and it is the one expensive per-frame stage that was
        # never given a cadence gate like its neighbours (`% 5`, `% 6`, `% 10`, `% 15`).
        #
        # Writing the same scene thirty times a second is also pointless as *memory*: consecutive
        # frames describe one moment, so this stored ~30 near-identical rows per second and then
        # evicted them again to stay under the 1000-row cap — churning the episodic memory it was
        # supposed to be building. Gating on a changed cue set keeps one row per actual scene
        # change, which is what "what did I see" wants to retrieve.
        # A change gate ALONE is not enough, and measuring it live is what showed why: gating on
        # "the cue set changed" fires hardest exactly while the user is walking, which is when the
        # frame budget matters most. Measured on this machine against the live phone stream, one
        # `process_scene` write costs:
        #     _embed_documents (1 doc, SentenceTransformer on CPU)   760.2 ms
        #     _enforce_capacity at the 1000-row cap                   75.6 ms
        # ~836 ms of background CPU per write. It runs in a daemon thread so it never blocks this
        # function directly, but sentence-transformers holds the GIL for most of that, and the
        # observed effect was the frame pipeline collapsing from 26 fps to 8 fps with frame age
        # p95 going from 114 ms to 1693 ms — intermittently, whenever the scene started changing.
        # So the gate needs a TIME floor as well: at most one scene memory every
        # RAG_SCENE_MIN_INTERVAL_S, and only when the scene actually changed. Episodic memory is
        # for "what did I see", which a few seconds of resolution serves perfectly well.
        scene_signature = tuple(sorted(set(visual_cues)))
        _now = time.time()
        if (scene_signature
                and scene_signature != self._last_scene_signature
                and _now - self._last_scene_write_at >= RAG_SCENE_MIN_INTERVAL_S):
            self._last_scene_signature = scene_signature
            self._last_scene_write_at = _now
            self.rag_orchestrator.process_scene(visual_cues, location=current_loc_string)
        adl_warning = self.adl_monitor.check_appliance_state(visual_cues)
        
        # C-1: Pass sensible default destination instead of None (now handled by get_route default)
        proposed_action = self.routing_engine.get_route(current_location=current_loc_raw, destination=None, objective="SAFEST")
        
        # Feature 113: Progressive Independence Mode.
        # BUG-41 fix: the familiarity score was hardcoded to 0.85 and
        # progressive_independence_mode() returns the SILENT MODE string for anything above 0.80.
        # The condition was therefore *always* true, so the freshly computed A* instruction was
        # discarded on every single frame and the user was permanently told to rely on their cane —
        # the navigation engine's output never reached them at all. Familiarity is now derived from
        # how often this route node has actually been visited.
        # S6: two signals, deliberately. `route_familiarity` is per-frame and rises just from
        # standing still; `independence_mode` counts *completed journeys*, which is what actually
        # earns silence. Route-level evidence wins when it exists, because it is the stronger
        # claim; otherwise we fall back to the node-level curve.
        current_destination = "front_door"
        if self.independence_mode.should_suppress_guidance(current_loc_string, current_destination):
            proposed_action = ("SILENT MODE: Route is familiar. Rely on your white cane — "
                               "I will still call out anything dangerous.")
        else:
            familiarity = self.routing_engine.route_familiarity(current_loc_string)
            proposed_action = self.routing_engine.progressive_independence_mode(
                familiarity, proposed_action)
        
        # C-3: Loud mock fallback
        if not hasattr(self, 'vision_engine_online') or not self.vision_engine_online:
            proposed_action = "HALT. VISION ENGINE OFFLINE. PLEASE RELY ON WHITE CANE."
        
        action_decision = proposed_action
        urgency = 1
        julia_physics_note = ""
        
        # =========================================================================
        # PHASE 5 WIRING: ORPHANED SOFTWARE FEATURES
        # =========================================================================
        
        # 1. Chair Seating Finder
        # BUG-16 fix: this used to build a list of (x, y, w, h) *tuples*, but
        # chair_seating_finder() calls .get() on each element and expects dicts carrying
        # metric 'x'/'y' plus 'label' and 'occupied'. Every invocation would have raised
        # AttributeError. It also passed raw pixel coordinates into a function that reports
        # metres and clock bearings. Detections are now converted to the metric contract using
        # the same monocular depth the C++ kinematics engine already computed.
        chair_dets = [d for d in cpp_detections if "chair" in d.get("label", "").lower()]
        if chair_dets:
            seats = []
            for d in chair_dets:
                depth_m = float(d.get("depth_m") or d.get("distance") or 3.0)
                cx_px = d.get("x", 0) + d.get("width", 0) / 2.0
                lateral_m = ((cx_px / 640.0) - 0.5) * depth_m * 1.2  # approx. horizontal FOV scaling
                seats.append({
                    "label": "chair",
                    "occupied": bool(d.get("occupied", False)),
                    "x": lateral_m,
                    "y": depth_m,
                })
            chair_hint = self.routing_engine.chair_seating_finder((0.0, 0.0), seats)
            if "No empty" not in chair_hint:
                action_decision += f" | {chair_hint}"
                
        # 2. ATM Skimmer Checks
        if "atm" in str(visual_cues).lower() or "keypad" in str(visual_cues).lower():
            atm_warning = self.routing_engine.cyber_physical_security(visual_cues)
            if "WARNING" in atm_warning:
                action_decision += f" | {atm_warning}"
                urgency = 4
                
        # Feature 117: Safe Haven Emergency Routing
        if urgency >= 4:
            # S13: pass the resolved position so this routes over the real floor plan instead
            # of returning the old invented "Cafe 50m ahead". Falls back to an explicit
            # stand-still instruction when we cannot place the user.
            safe_haven = self.routing_engine.safe_haven_emergency_routing(True, current_loc_raw)
            if safe_haven:
                action_decision += f" | {safe_haven}"
                
        # Feature 106: OOD Data Shift Detector
        avg_confidence = sum([d.get("confidence", 0.9) for d in cpp_detections]) / len(cpp_detections) if cpp_detections else 0.9
        # BUG-44 fix: this is the only place in the real (non-mock) request path that ever computes
        # a live confidence number. Stash it so rust_heartbeat_loop can send something real to Rust
        # instead of only ever reflecting mock_cpp_publisher.py's fabricated value.
        self.last_ai_confidence = avg_confidence
        ood_status = self.ood_detector.check_shift(avg_confidence, "unknown")
        if "DEGRADATION" in ood_status:
            action_decision = f"OOD WARNING: {ood_status} | {action_decision}"
            urgency = max(urgency, 4)
                
        # Feature 109: Geographic Model Drift Monitor
        # Records this cell's confidence, then warns if the *history* of this cell is poor —
        # which is knowledge no single frame can supply.
        if self.last_gps_fix:
            lat = self.last_gps_fix.get("latitude")
            lon = self.last_gps_fix.get("longitude")
            if lat is not None and lon is not None:
                self.drift_monitor.record(lat, lon, avg_confidence)
                drift = self.drift_monitor.check(lat, lon)
                if drift["drift"]:
                    action_decision += f" | {drift['warning']}"
                    urgency = max(urgency, 3)

        # Feature 93: Social Dynamics Agent
        social_cue = ""
        if self._frame_index % 10 == 0:
            social = self.social_agent.read_scene(cpp_detections)
            social_cue = social["cue"]
            if social_cue:
                action_decision += f" | {social_cue}"

        # Feature 96: Temporal Planning Agent — advance any multi-step goal the user set.
        plan_update = self.planner.observe(visual_cues)
        if plan_update:
            action_decision += f" | {plan_update}"

        # Feature 103: surface accumulated doubt rather than acting confident about a guess.
        if uncertainty_advice:
            action_decision += f" | {uncertainty_advice}"
            urgency = max(urgency, 3)

        # Feature 22: the reflex outranks everything the slow path concluded.
        if peripheral_alert:
            action_decision = f"{peripheral_alert} | {action_decision}"
            urgency = 5

        # 3. Byzantine Fault Tolerance (Critical Actions)
        if ("HALT" in action_decision or "WARNING" in adl_warning or "Overhang" in str(dl_hazards)):
            urgency = 5

        # =========================================================================
        # FEATURE 92: SHADOW EVALUATOR — the rigid veto, run BEFORE the probabilistic vote.
        # Consensus voting on a malformed or ungrounded instruction is wasted compute; worse,
        # three LLM personas can agree on a hallucination. The Shadow Evaluator is hard-coded
        # rules an LLM cannot argue with, so it goes first and fails closed.
        # =========================================================================
        shadow_verdict = self.shadow_evaluator.evaluate(
            action_decision, {"hazard_critical": urgency >= 5}
        )
        if not shadow_verdict["approved"]:
            self.xai.log_reasoning("Shadow Evaluator veto", shadow_verdict["reason"])
            action_decision = ("HALT. I cannot verify that instruction is safe. "
                               "Stop and use your cane.")
            urgency = 5

        # LATENCY-05: the BFT consensus vote is an ASYNCHRONOUS AUDITOR, not a blocking per-frame gate.
        #
        # What this used to do: `await run_in_executor(multi_prompt_consistency_agent, ...)` on
        # every frame where `urgency > 2`. That function (agents.py:99) runs THREE sequential
        # Mistral-7B generations over a 4.37 GB Q4_K_M through llama.cpp on the CPU. Measured on
        # this machine that is seconds, not milliseconds, and `_lazy_load_models()` additionally
        # pulls 4.37 GB off disk on the first call — mid-walk.
        #
        # `run_in_executor` keeps the event loop alive but does NOT help here, because the capture
        # loop awaits `process_video_frame` before it reads the next frame. So the entire vision
        # pipeline stopped for the duration of the vote. It was also not cadence-gated, unlike
        # every other expensive stage in this function (`% 5`, `% 6`, `% 10`, `% 15`), and
        # `urgency > 2` is easy to reach — the GPS drift warning, epistemic uncertainty advice and
        # ADL warnings all set 3 on their own.
        #
        # Why async is SAFER here, not merely faster. Blocking the pipeline for seconds while a
        # blind user keeps walking is itself the hazard: during the vote no new frame is read, no
        # obstacle is detected, no reflex can fire, and the frame that eventually arrives is
        # seconds stale. Trading "consensus before this frame's advice" for "consensus within a
        # second or so, while perception keeps running" strictly increases the number of frames
        # that get looked at. The rigid tier is unaffected: ShadowEvaluatorAgent above already ran
        # synchronously, is hard-coded rules rather than three LLM personas, and already fails
        # closed — it remains the per-frame veto. This is the probabilistic second opinion.
        #
        # A rejection is sticky: once the vote comes back DANGEROUS for an action, that verdict is
        # applied on every subsequent frame proposing the same action, so a rejected manoeuvre is
        # not merely late, it stays halted until the situation changes.
        if urgency > 2 and "HALT" not in action_decision:
            verdict = self._bft_consult(action_decision)
            if verdict is False:
                action_decision = "HALT. SAFETY CONSENSUS REJECTED ACTION."
                urgency = 5

        # LATENCY-10: the chain-of-thought log is ONE AT A TIME, on its own thread, at a cadence.
        #
        # This was `loop.create_task(asyncio.to_thread(evaluate_and_log_scene, ...))` on every
        # frame where `urgency >= 3`. That method runs a full Ollama llama3 generation. At 25 fps
        # with hazards firing it queued ~25 LLM generations per SECOND, each taking seconds, onto
        # `asyncio.to_thread`'s DEFAULT executor - the same pool the detector's own
        # `run_in_executor(None, ...)` uses. Measured in the user's live session: the `perception`
        # stage inflated from ~20 ms to **6629 ms**, and frame age reached 75 s.
        #
        # Third instance of one pattern (LATENCY-05 blocking, LATENCY-09 competing, now this):
        # expensive model work started per-frame with no cadence gate and no in-flight guard. Same
        # shape of fix as `_bft_consult` - skip while one is running, honour a floor between
        # dispatches, and keep it off the pool the frame path needs.
        #
        # Dropping the ones that arrive mid-generation loses nothing: this is a post-hoc
        # explanation for the black box, not a safety control. Nothing waits on it and no decision
        # reads it.
        if urgency >= 3 and not self._cot_inflight:
            _now_cot = time.time()
            if _now_cot - self._cot_last_at >= COT_MIN_INTERVAL_S:
                self._cot_inflight = True
                self._cot_last_at = _now_cot
                _cot_fut = asyncio.get_running_loop().run_in_executor(
                    self._cot_executor,
                    self.rag_orchestrator.evaluate_and_log_scene,
                    visual_cues, current_loc_string, "High urgency threat detected")
                _cot_fut.add_done_callback(lambda _f: setattr(self, "_cot_inflight", False))

        # =========================================================================
        # PHASE 1 WIRING: JULIA PHYSICS ON HIGH-HAZARD VEHICLE DETECTIONS
        # Dispatches async ZMQ REQ to Julia (:5555) when a high-hazard vehicle is
        # detected in the frame. CRITICAL_PHYSICS_TIMEOUT_MS caps the wait; see its definition.
        # =========================================================================
        # "autorickshaw" is here because Feature 21 rewrites qualifying COCO detections to that
        # label; without it the Indic adapter would silently remove vehicles from the physics
        # dispatch it was added to improve.
        vehicle_labels = {"bus", "car", "truck", "motorcycle", "bicycle", "autorickshaw"}
        high_hazard_vehicles = [
            d for d in cpp_detections
            if d.get("hazard_level", 0) >= 3 or d.get("label", "").lower() in vehicle_labels
        ]
        # LATENCY-07: the breaker gates this dispatch too. This is the single most expensive physics
        # call in the frame (CRITICAL_PHYSICS_TIMEOUT_MS = 45 ms) and it builds its own socket
        # rather than going through `julia_request`, so without this check a dead Julia would keep
        # charging the frame budget 45 ms here even while every enrichment call short-circuited.
        _julia_breaker_open = (
            _julia_consecutive_failures >= _JULIA_BREAKER_THRESHOLD
            and time.time() - _julia_breaker_opened_at < _JULIA_BREAKER_COOLDOWN_S)
        if high_hazard_vehicles and _julia_breaker_open:
            julia_physics_note = "[Julia: unavailable]"
        elif high_hazard_vehicles:
            # BUG-25 fix: julia_req.close() sat on the happy path only. Any exception between
            # socket creation and that line (a send failure, a malformed reply, a JSON error) leaked
            # the socket and its file descriptor. At 30 fps with a flaky Julia service this exhausts
            # the process FD limit within minutes and takes the whole orchestrator down.
            julia_req = None
            try:
                julia_req = zmq_ctx.socket(zmq.REQ)
                julia_req.setsockopt(zmq.LINGER, 0)
                julia_req.connect("tcp://127.0.0.1:5555")
                top = high_hazard_vehicles[0]
                # A2: mass 0.0 means "unknown — Julia, estimate it from bbox volume".
                # C++ KinematicsEngine::EstimateDynamicMass already returns a real semantic mass for
                # known classes and 0.0f otherwise, so passing it straight through is correct.
                # (See BUG-22 in julia_engine/bridge.jl — Julia used to discard a real 1500 kg car.)
                mass_val = float(top.get("mass") or 0.0)

                # BUG-23 fix: the closing velocity sign convention was inverted across the boundary.
                # C++ reports velocityZ < 0 for an object getting *closer* (depth shrinking), but
                # Julia's calculate_ttc returns Inf for any closing_velocity <= 0. So every genuinely
                # approaching vehicle produced TTC = Inf, is_critical_threat = false, and the
                # "HALT. CRITICAL VEHICLE THREAT" branch was unreachable — the Julia physics tier was
                # structurally incapable of ever flagging the hazard it exists to catch.
                vel_raw = top.get("velocity")
                if isinstance(vel_raw, (list, tuple)) and len(vel_raw) >= 3:
                    velocity_z = float(vel_raw[2])
                else:
                    velocity_z = float(vel_raw) if isinstance(vel_raw, (int, float)) else 0.0
                closing_speed = max(0.0, -velocity_z)  # positive == approaching

                # BUG-24 fix: `distance` was reverse-derived from time_to_collision
                # (`max(ttc * 5, 1.0)`), which asked Julia to recompute TTC from a number already
                # derived from TTC — a circular estimate pinned to an arbitrary 5 m/s. The tracker
                # publishes real monocular depth; use it.
                distance_m = float(top.get("depth_m") or top.get("distance") or 0.0)
                if distance_m <= 0.0 and closing_speed > 0.0:
                    distance_m = max(float(top.get("time_to_collision", 3.0)) * closing_speed, 1.0)
                if distance_m <= 0.0:
                    distance_m = 100.0  # no depth and no closing motion: treat as far away

                payload = {
                    "mass": mass_val,
                    "bbox_w_m": float(top.get("width", 100)) / 100.0,
                    "bbox_h_m": float(top.get("height", 100)) / 100.0,
                    "bbox_d_m": float(top.get("depth", 4.0)),
                    "velocity": closing_speed,
                    "distance": distance_m,
                    # PHONE BRIDGE §3: pass the age of the observation through to the physics
                    # tier. `distance` above is already forward-predicted; these let Julia (and
                    # anyone reading a black-box log) see how much extrapolation is baked in.
                    "frame_timestamp_ns": self.last_frame_capture_ns,
                    "frame_age_s": round(frame_age_s, 4),
                }
                await julia_req.send_json(payload)
                # Latency-budget fix: was a flat 150ms — three times the entire per-frame target
                # on its own, before anything else in this pipeline has run. Still the most
                # generous timeout in this function (see CRITICAL_PHYSICS_TIMEOUT_MS's comment)
                # because a missed real vehicle threat is worse than a missed physics refinement,
                # but it can no longer single-handedly consume the whole frame budget.
                if await julia_req.poll(CRITICAL_PHYSICS_TIMEOUT_MS):
                    julia_reply = await julia_req.recv_json()
                    _julia_consecutive_failures = 0    # LATENCY-07: a good answer closes the breaker
                    ttc = julia_reply.get("ttc_seconds", 99)
                    lethality = julia_reply.get("lethality_index", 0)
                    is_critical = julia_reply.get("critical_threat_flag", False)
                    julia_physics_note = f"[Julia Physics: TTC={ttc:.1f}s, Lethality={lethality:.2f}]"
                    if is_critical:
                        action_decision = f"HALT. CRITICAL VEHICLE THREAT. {julia_physics_note} | {action_decision}"
                        urgency = 5
                    else:
                        action_decision += f" | {julia_physics_note}"
                else:
                    _julia_consecutive_failures += 1
                    if _julia_consecutive_failures == _JULIA_BREAKER_THRESHOLD:
                        _julia_breaker_opened_at = time.time()
                        logger.warning(f"[Julia] Circuit breaker opened from the critical TTC "
                                       f"dispatch for {_JULIA_BREAKER_COOLDOWN_S}s.")
                    julia_physics_note = "[Julia: timeout]"
            except Exception as _je:
                _julia_consecutive_failures += 1
                logger.warning(f"[Julia] Physics dispatch failed: {type(_je).__name__}: {_je}")
                julia_physics_note = "[Julia: unavailable]"
            finally:
                if julia_req is not None:
                    julia_req.close()
        _stage_times_ms["critical_physics"] = round((time.time() - start_time) * 1000, 1)

        # =========================================================================
        # S1: THE NINE PREVIOUSLY-UNREACHABLE JULIA PHYSICS FUNCTIONS
        # Each is gated on the specific scene condition it exists to answer, so a normal frame
        # makes zero extra ZMQ calls. All go through `julia_request`, which owns the socket
        # lifetime and returns a status dict instead of raising — Julia being down degrades the
        # commentary, never the navigation.
        #
        # Latency-budget fix: these four used to be four SEPARATE, SEQUENTIALLY-AWAITED calls,
        # each defaulting to julia_request's old 150ms timeout. None depends on another's
        # result, so the one frame where every condition fires at once — a turning truck, on a
        # wet surface, with a ball AND an erratic dog in view, all at once, while Julia is slow to
        # answer — used to cost up to 4 * 150ms = 600ms. That is not a contrived worst case: all
        # four conditions are independently ordinary, and they compounded because nothing here
        # ever ran them together. They now dispatch concurrently via asyncio.gather, so the worst
        # case is bounded by the single slowest call, not their sum, at ENRICHMENT_TIMEOUT_MS
        # each — and the whole block is skipped outright if the frame has already spent most of
        # its budget by the time it gets here, rather than spending any more of it on commentary.
        # =========================================================================
        try:
            calls = {}  # key -> Julia request payload, only for conditions that fired this frame

            # Blueprint #54 — a turning bus/truck swings its rear over the pavement.
            large_turning = [
                d for d in cpp_detections
                if str(d.get("label", "")).lower() in ("bus", "truck")
                and abs(float(d.get("lateral_velocity", 0) or 0)) > 0.3
            ]
            if large_turning:
                _top_vehicle = large_turning[0]
                calls["trailer_swing"] = {
                    "type": "trailer_swing",
                    "velocity": abs(float(_top_vehicle.get("speed", 8.0) or 8.0)),
                    "turn_radius": max(3.0, float(_top_vehicle.get("turn_radius", 12.0) or 12.0)),
                    "trailer_length": 8.0,
                    "is_large_vehicle": True,
                }

            # Blueprint #57 — is the surface we just flagged actually slippery?
            if any("Wet" in str(h) or "slippery" in str(h).lower() for h in dl_hazards):
                # Deep-scan fix (preserved): `wet` is guaranteed bound whenever this executes —
                # the dl_hazards check above can only be true when phase 2 (which sets `wet`) ran.
                calls["slipperiness"] = {
                    "type": "slipperiness",
                    "optical_reflection": float(wet.get("spill_ratio", 0.9)),
                }

            # Blueprint #52 — a ball rolling across the path implies a child chasing it.
            balls = [d for d in cpp_detections if "ball" in str(d.get("label", "")).lower()]
            if balls:
                calls["hidden_threats"] = {
                    "type": "hidden_threats",
                    "objects": [{
                        "label": "ball",
                        "velocity": abs(float(b.get("speed", 0) or 0)),
                        "x": float(b.get("x", 0) or 0),
                        "y": float(b.get("y", 0) or 0),
                    } for b in balls],
                }

            # Blueprint #51 — widen the buffer for unpredictable classes (Feature 21 supplies
            # the Indic taxonomy label this keys off).
            erratic = [d for d in cpp_detections if float(d.get("erratism", 1.0) or 1.0) >= 2.0]
            if erratic:
                calls["erratism_score"] = {
                    "type": "erratism_score",
                    "target_type": str(erratic[0].get("indic_class", "unknown")).replace(" ", "_"),
                }

            if calls:
                _elapsed_ms = (time.time() - start_time) * 1000
                if _elapsed_ms > FRAME_BUDGET_MS - ENRICHMENT_RESERVE_MS:
                    logger.info(f"[Latency budget] Skipped {len(calls)} extended physics call(s) "
                                f"— {_elapsed_ms:.1f}ms already elapsed this frame.")
                else:
                    _keys = list(calls.keys())
                    _results = await asyncio.gather(
                        *(julia_request(calls[k], timeout_ms=ENRICHMENT_TIMEOUT_MS) for k in _keys),
                        return_exceptions=True,
                    )
                    by_key = {k: (r if isinstance(r, dict) else {"status": "unavailable"})
                              for k, r in zip(_keys, _results)}

                    if by_key.get("trailer_swing", {}).get("encroaches_sidewalk"):
                        action_decision = ("HALT. Turning vehicle is swinging onto the pavement. "
                                           f"| {action_decision}")
                        urgency = 5

                    if by_key.get("slipperiness", {}).get("advice"):
                        action_decision += f" | {by_key['slipperiness']['advice']}"
                        urgency = max(urgency, 3)

                    if by_key.get("hidden_threats", {}).get("count", 0) > 0:
                        action_decision = ("HALT. A ball just crossed your path — "
                                           f"a child may follow. | {action_decision}")
                        urgency = 5

                    if float(by_key.get("erratism_score", {}).get("erratism", 0) or 0) >= 2.0:
                        action_decision += (f" | Give the {erratic[0].get('indic_class', 'animal')} "
                                            f"extra room — its movement is unpredictable.")
                        urgency = max(urgency, 3)
        except Exception as _pe:
            # Physics enrichment must never take down the frame handler.
            logger.warning(f"[Julia] Extended physics pass failed: {type(_pe).__name__}: {_pe}")

        # =========================================================================
        # FACE RECOGNITION: advisory person identity annotation
        # Runs AFTER all safety/TTC/urgency decisions are complete and committed.
        # A wrong or slow face match cannot influence navigation or halt actions.
        #
        # Latency-budget fix: that same fact — this can never affect navigation — is exactly what
        # makes it safe to shed under time pressure. It involves decoding the frame a second time
        # AND a real HTTP round trip to the face_recognition_service sidecar, so it is one of the
        # more expensive optional stages in this function, not one of the cheaper ones.
        # =========================================================================
        # LATENCY-14: whatever the last completed background lookup produced. Never computed
        # here — see _face_lookup_and_react.
        face_annotation = _face_annotation
        person_dets = [d for d in cpp_detections if d.get("label", "").lower() == "person"]
        _elapsed_before_face_ms = (time.time() - start_time) * 1000
        # FACE-01: a rate limit plus a staleness valve, instead of a per-frame race the frame
        # always lost. See _FACE_REC_MIN_INTERVAL_S for why the old gate never opened.
        global _face_last_attempt_ts, _last_face_name, _last_face_ts, _face_inflight
        if '_last_face_name' not in globals():
            _last_face_name = ""
            _last_face_ts = 0.0

        _face_due = (time.time() - _face_last_attempt_ts) >= _FACE_REC_MIN_INTERVAL_S
        if _FACE_REC_ENABLED and person_dets and not _face_due:
            pass  # not due yet — silent, this is the normal case and not worth a log line
        elif _FACE_REC_ENABLED and person_dets and _elapsed_before_face_ms > _FACE_REC_MAX_ELAPSED_MS:
            logger.info(f"[Latency budget] Skipped face recognition — frame already "
                        f"{_elapsed_before_face_ms:.1f}ms old, past the "
                        f"{_FACE_REC_MAX_ELAPSED_MS:.0f}ms staleness limit.")
        elif _FACE_REC_ENABLED and person_dets:
            # LATENCY-14: DISPATCH, do not await.
            #
            # This used to `await _recognize_face(...)` inline, so every frame that triggered it
            # carried the sidecar's whole round trip — up to the 500 ms client timeout — inside its
            # own latency, plus a redundant JPEG decode and re-encode (4.5 ms P50, see
            # _recognize_face). Face identity is ADVISORY: it runs after every safety decision is
            # committed, nothing waits on it, and no navigation output reads it. Work like that
            # must not sit in the critical path at all.
            #
            # Same shape as the CoT dispatch above: an in-flight guard, a cadence floor, and the
            # result consumed on a later frame. The consumer below reads whatever the last
            # completed lookup produced, which is at most _FACE_REC_MIN_INTERVAL_S old — a person
            # does not stop being who they are in two seconds, and the enrolment dwell already
            # works on a five-second timescale.
            #
            # Cost now on the frame path: a timestamp comparison and a task creation.
            _face_last_attempt_ts = time.time()
            if not _face_inflight:
                _face_inflight = True
                _face_task = asyncio.get_running_loop().create_task(
                    _face_lookup_and_react(data, manager))
                _face_task.add_done_callback(_face_task_done)

        # Attach the cached face name to the largest person detection, holding it across the
        # frames between lookups so the label does not flicker.
        #
        # FACE-04: as `person_name`, NOT by overwriting `label`. The label is consumed by
        # `speech_composer._with_article`, which knows "person" -> "a person" and falls back to
        # article-prefixing anything else — so overwriting it made the spoken hazard warning come
        # out as "Move slightly right to avoid an ayush". A person's name is not a noun the
        # obstacle grammar can decline, and the identity has its own utterance now anyway.
        if _FACE_REC_ENABLED and person_dets and _last_face_name and (time.time() - _last_face_ts) < 5.0:
            largest_person = max(person_dets, key=lambda d: (d.get("w", d.get("width", 0)) * d.get("h", d.get("height", 0))), default=None)
            if largest_person:
                largest_person["person_name"] = _last_face_name

        _stage_times_ms["enrichment"] = round((time.time() - start_time) * 1000, 1)

        # SPEECH-01: two audiences, two strings.
        #
        # `output_text` stays exactly as it was — it is the websocket reply, the dashboard's
        # telemetry line and what the tests assert on, and all three WANT the diagnostics.
        # `spoken_text` is composed separately, from the structured detections rather than from
        # this accumulated string, and is the only thing handed to the TTS engine.
        #
        # Deriving speech from `action_decision` is what put "[Julia Physics: TTC=1.3s,
        # Lethality=0.42]" and "[DEFERRED - COGNITIVE LOAD 0.42]" into a blind user's ear. The
        # problem was never the wording; it was that every stage in this function appends its
        # diagnostics to one string, so the next diagnostic anyone adds would leak the same way.
        # Composing from data instead closes the whole class. See speech_composer.py.
        output_text = f"{vqa_response} {adl_warning} {action_decision} {face_annotation} Vision Detected: {len(cpp_detections)} hazards"

        spoken_text = speech_composer.compose(
            cpp_detections,
            halt="HALT" in action_decision,
            reflex=peripheral_alert,
        )
        # A VQA answer is a direct reply to something the user asked out loud, so it is spoken
        # verbatim ahead of the navigation cue rather than being replaced by it.
        if vqa_response:
            spoken_text = f"{vqa_response} {spoken_text}"
        try:
            speech_composer.assert_speakable(spoken_text)
        except ValueError as _leak:
            # Degrade, never crash, and never silently speak the leak: fall back to the safest
            # instruction there is and say loudly that something upstream is wrong.
            logger.error(f"[SPEECH-01] {_leak}")
            spoken_text = "Stop."
        
        mock_azimuth = 0.0
        if cpp_detections:
            # Sort detections by hazard level or time_to_collision to pan audio towards most critical threat
            sorted_dets = sorted(cpp_detections, key=lambda d: d.get("hazard_level", 0), reverse=True)
            most_urgent = sorted_dets[0]
            # Center of bbox
            cx = most_urgent.get("x", 320) + (most_urgent.get("width", 0) / 2)
            # Map 0-640 pixel space to -90 to 90 degrees azimuth
            mock_azimuth = ((cx / 640.0) - 0.5) * 180.0

            # PHONE BRIDGE: head-pose correction. That azimuth is expressed in the camera frame of
            # `frame_age_s` ago — ~105 ms median, 160 ms at p99. The head has moved since. An
            # ordinary glance is ~90 deg/s, so the cue is up to ~15 degrees stale, which is enough
            # to place "vehicle on your left" in front of the user; a fast turn is worse. The
            # rotation vector is interpolated to the frame's own capture instant and subtracted, so
            # the pan describes where the hazard is relative to where the head is pointing NOW.
            # Zero when there is no pose history, which degrades to the uncorrected azimuth rather
            # than to a fabricated rotation.
            _phone = self.phone_source()
            if _phone is not None and self.last_frame_capture_ns:
                self.last_head_yaw_delta_deg = _phone.head_yaw_delta_deg(
                    self.last_frame_capture_ns)
                mock_azimuth = max(-90.0, min(90.0,
                                              mock_azimuth - self.last_head_yaw_delta_deg))


        # =========================================================================
        # FEATURE 115: COGNITIVE LOAD MONITORING
        # At a chaotic intersection, an extra low-priority utterance displaces attention rather
        # than adding information. The monitor raises the urgency floor with the scene's demand.
        # The invariant enforced inside `should_speak` is that urgency 5 is NEVER suppressed —
        # this gate can quieten the assistant, it can never silence a critical alert.
        # =========================================================================
        hazard_count = sum(1 for d in cpp_detections if d.get("hazard_level", 0) >= 3)
        cognitive_load = self.load_monitor.score(cpp_detections, hazard_count=hazard_count)
        self._last_cognitive_load = cognitive_load
        # ADMIN-02, once per frame rather than twice inside the dict below.
        _battery_pct, _battery_src = _battery_reading(self.phone_source())

        # UX-03: never speak about a frame that is already stale.
        #
        # The source drains to the newest frame, so what this function processes is always the
        # freshest one available — but "freshest available" is not the same as "fresh". When the
        # pipeline falls behind, the newest frame can still be hundreds of milliseconds or seconds
        # old (measured at up to 17 s on the CPU backend), and speaking guidance derived from it
        # describes a world the user has already walked through. Text and telemetry for such a
        # frame remain useful — the dashboard and the box viewer want them — but the spoken
        # channel is the one the user cannot skim, re-read or ignore, so it gets the strict gate.
        #
        # Critical warnings are exempt: a stale HALT is still worth hearing, because the hazard
        # that triggered it is far more likely to still be there than not.
        frame_stale = (frame_age_s * 1000.0) > SPEECH_MAX_FRAME_AGE_MS
        if frame_stale and urgency < 5:
            tts_response = {}
            action_decision += f" [SKIPPED - STALE FRAME {frame_age_s * 1000:.0f} ms]"
        elif self.assistance_paused and urgency < 5:
            tts_response = {}
            action_decision += " [MUTED BY CAREGIVER - ROUTINE]"
        elif self.user_is_speaking:
            tts_response = {}
            action_decision += " [MUTED BY VAD - USER SPEAKING]"
        elif not self.load_monitor.should_speak(urgency, cognitive_load):
            tts_response = {}
            action_decision += f" [DEFERRED - COGNITIVE LOAD {cognitive_load:.2f}]"
        else:
            # Deep-scan fix: see the field comments in __init__ for why this dedup exists. Never
            # applies at urgency >= 4 (matches the existing "urgency 5 is never suppressed"
            # invariant a few lines up, extended down to 4 since a HALT-level warning must be
            # allowed to repeat rather than go silent because the last frame said something
            # textually similar) — for anything below that, only actually queue speech when the
            # text changed, or enough time has passed that a persisting situation is worth
            # reconfirming rather than leaving the user with stale, silently-expired guidance.
            now_ts = time.time()
            # UX-02: the reconfirm interval now scales with urgency, and routine chatter does not
            # reconfirm at all.
            #
            # It was a flat 8 s for everything, so on a calm street with nothing to report the
            # system re-spoke "Appliances appear safe. SILENT MODE: ... Vision Detected: 0 hazards"
            # every 8 seconds, forever. Reported by the user as not wanting to hear the same log
            # again and again when there is no threat — and they are right that it is worse than
            # merely annoying: an assistant that talks constantly when nothing is happening trains
            # the listener to tune it out, which is precisely the wrong reflex to build in someone
            # who depends on it to hear a real warning.
            #
            # A reconfirmation exists so a PERSISTING HAZARD does not go silent and get forgotten.
            # That rationale applies to urgency 3+; it does not apply to "everything is fine",
            # which needs saying once. So: 3+ still reconfirms on the original 8 s cadence, and
            # routine guidance speaks on change only. Nothing here can suppress urgency >= 4,
            # which still bypasses the dedup entirely one line below.
            text_changed = output_text != self._last_spoken_text
            reconfirm_interval = 8.0 if urgency >= 3 else ROUTINE_RECONFIRM_S
            due_for_reconfirm = (reconfirm_interval > 0
                                 and (now_ts - self._last_spoken_ts) >= reconfirm_interval)

            # UX-07: a floor on how often ROUTINE guidance may speak, even when the text changed.
            #
            # Removing the periodic reconfirm (UX-02) was not enough on its own, because the other
            # door was still open: `text_changed`. The routine decision string is rebuilt from
            # live detections every frame, so it flickers — "MOVEMENT RIGHT. STOP." one frame,
            # something slightly different the next — as boxes jitter by a few pixels or a
            # borderline detection crosses the confidence threshold. Every flicker read as "new
            # information" and queued another utterance, which is why the voice kept talking after
            # UX-02. This is not the scene changing; it is estimator noise being narrated.
            #
            # So routine speech now also has to wait ROUTINE_MIN_GAP_S since it last spoke.
            # Anything at urgency >= 3 is exempt: a real hazard whose description genuinely
            # changes ("car approaching" -> "car approaching fast") must be allowed to say so
            # immediately, and urgency >= 4 still bypasses this whole block.
            routine_too_soon = (urgency < 3
                                and (now_ts - self._last_spoken_ts) < ROUTINE_MIN_GAP_S)
            if routine_too_soon:
                text_changed = False
                due_for_reconfirm = False

            # SAFETY-02: tell the arbiter what the world looks like NOW, before anything is
            # queued. This is the single input that lets it distinguish "an old observation that
            # is still true" from "an old observation the world has moved past".
            #
            # The token is the SPOKEN TEXT, and that is deliberate rather than lazy: two frames
            # that produce the same sentence describe, as far as the user is concerned, the same
            # world — so an utterance from the earlier one is still correct and must not be
            # discarded. The moment the sentence changes, the world has changed in a way the user
            # would have heard, and anything still queued from before it is obsolete.
            #
            # Called on EVERY frame that reaches here, not only frames that speak, so that a
            # queued utterance is invalidated by perception the instant the scene changes — even
            # if the new scene has nothing worth saying (an obstacle simply disappearing).
            _state_token = spoken_text.strip() or "clear"
            self.tts_mixer.observe_perception(self._frame_index, _state_token)

            # VOICE-03 / PART 4 + PART 7: two gates on ROUTINE speech only.
            #
            #   * navigation not started -> the user has not asked to be navigated at, so do not
            #     narrate hazards at them. Perception, telemetry and the dashboard stay fully
            #     live; only the spoken channel is quiet.
            #   * a conversation is open -> do not talk over a question the user is answering.
            #
            # Urgency >= 4 bypasses BOTH. A critical hazard is spoken whatever state the assistant
            # is in and whatever the user is in the middle of saying, which is the one rule in
            # this file that must never acquire an exception.
            _routine_blocked = (
                urgency < speech_arbiter.CRITICAL_URGENCY
                and (not _assistant.navigation_running or _assistant.suppress_routine_speech)
            )
            if _routine_blocked:
                tts_response = {}
            elif urgency >= 4 or text_changed or due_for_reconfirm:
                # SPEECH-01: `spoken_text`, not `output_text`. The dedup below still keys on
                # output_text so that a change only visible in telemetry does not re-trigger
                # speech that is word-for-word identical.
                # Kept on one line up to `spoken_text` on purpose: test_speech_composer asserts
                # the literal `generate_speech(spoken_text`, which is how it guarantees the ear
                # gets the composed sentence and never the telemetry line.
                tts_response = self.tts_mixer.generate_speech(spoken_text,
                    urgency=urgency, lang=self.preferred_language,
                    azimuth=mock_azimuth,
                    frame_id=self._frame_index,
                    # BUG-49: the CORRECTED age, not the raw device stamp. `last_frame_capture_ns`
                    # is the phone's elapsedRealtimeNanos (from ITS boot), so `time.time() -
                    # capture_ts` in _speech_worker was differencing two unrelated epochs and the
                    # `[TTS] Speaking ... frame_age=` figure was nonsense — about 56 years in ms.
                    # Worse than unmeasured: it looked like a measurement.
                    capture_ts=(time.time() - self.last_frame_age_s
                                if getattr(self, 'last_frame_age_s', None) is not None else None),
                    generation=self._frame_index, state_token=_state_token)
                self._last_spoken_text = output_text
                self._last_spoken_ts = now_ts
            else:
                tts_response = {}
        pan_info = tts_response.get("spatial_metadata", {}).get("pan", "Center") if isinstance(tts_response, dict) else "Center"
        
        
        latency = (time.time() - start_time) * 1000
        fps = 1000.0 / latency if latency > 0 else 30
        _stage_times_ms["total"] = round(latency, 1)
        # LATENCY-02: publish the real measurement where the 2 s heartbeat can read it, instead of
        # the heartbeat asserting a constant next to it on the same channel.
        self.last_measured_latency_ms = round(latency)
        self.last_measured_fps = round(fps)
        # LATENCY-03: budget accounting. LAP_BUDGET_MS is the laptop-side compute budget — the
        # part of end-to-end latency this process actually controls. It is NOT the glass-to-glass
        # figure: on the phone path, capture, exposure, ISP, encode and transport are already
        # ~100 ms before a single byte reaches this function (blind app/LATENCY.md, measured on a
        # real S23 FE). Conflating the two produces a system that reports 12 ms while the user is
        # reacting to a 115 ms old world, which is the more dangerous of the two mistakes.
        if latency > LAP_BUDGET_MS:
            self.latency_budget_breaches += 1
            if _audio_should_emit("latency_budget", 5.0):
                # UX-04: say WHICH frame this is about and WHICH detector produced it.
                #
                # The old line reported a latency, a stage dict and a session-cumulative breach
                # count, with nothing tying it to a frame. Two questions could not be answered
                # from it, and both came up in practice: "is this the frame I am looking at, or
                # one from ten seconds ago?" and "is this the GPU detector or the CPU one?" —
                # the second mattering because the two differ by an order of magnitude and the
                # backend is chosen by an env var that is easy to have wrong. `age` is the frame's
                # own staleness, so a large `age` next to a small `total` means the pipeline is
                # behind rather than slow, which is a different fault with a different fix.
                logger.warning(
                    f"[frame #{self._frame_index} age={frame_age_s * 1000:.0f}ms "
                    f"backend={self.vision_backend_name}] "
                    f"Laptop pipeline latency {latency:.1f} ms exceeded the "
                    f"{LAP_BUDGET_MS:.0f} ms compute budget "
                    f"(breaches this session: {self.latency_budget_breaches}). "
                    f"Stages: {_stage_times_ms}")
        # TTS dispatch (generate_speech) only enqueues now (see BUG-80) rather than blocking on
        # synthesis/playback, so it is deliberately not its own stage here — by design it no
        # longer costs enough of this function's wall-clock time to be worth a checkpoint.
        
        # ADMIN-05: build the operator's aerial scene from detections the tracker ALREADY
        # produced. No extra inference, no image copy, no I/O — a comprehension over a few dozen
        # dicts on a thread that is already assembling a telemetry dict. Measured cost is below
        # the benchmark's resolution; see tests/test_spatial_state.py::TestItIsCheap.
        global _last_detections, _last_spatial
        _last_detections = cpp_detections
        _last_spatial = spatial_state.build_spatial_state(
            cpp_detections,
            frame_id=self._frame_index,
            # BUG-49 / ADMIN-05: age comes from `last_frame_age_s`, which the frame path has
            # ALREADY corrected for the clock domain. `last_frame_capture_ns` is the phone's
            # `elapsedRealtimeNanos` — counted from ITS boot — so differencing it against
            # time.time() subtracts two unrelated epochs. Doing exactly that here produced
            # `age_ms = 1788310883296` (about 56 years) in live telemetry, which would have made
            # the operator's freshness indicator permanently and silently wrong.
            capture_ts=(time.time() - self.last_frame_age_s
                        if getattr(self, 'last_frame_age_s', None) is not None else None),
            now_ts=time.time(),
            session_id=_live_session_id(),
            heading_deg=_device_heading_deg(),
            gps=self.last_gps_fix or None,
            navigation_active=_assistant.navigation_running,
            assistant_state=_assistant.state,
        )

        telemetry_dict = {
            "type": "telemetry",
            "data": {
                "spatial": _last_spatial,
                "guidance": _guidance.status(time.time()),
                "fps": round(fps),
                "latency": round(latency),
                # Latency-budget fix: where the total above went, stage by stage — perception
                # (frame decode + C++ vision call), critical_physics (the one TOP-hazard-vehicle
                # TTC dispatch), enrichment (the four extended Julia calls plus face recognition,
                # both budget-gated and both now safe to compare against `total` to see whether
                # shedding actually happened on a given frame). Cumulative from frame start, not
                # per-stage durations, so e.g. enrichment - critical_physics is that stage's cost.
                "stage_latency_ms": _stage_times_ms,
                # LATENCY-03: the budget and how often this session has missed it. Shown next to
                # the latency tile so "12 ms" and "12 ms, over budget 40% of frames" are
                # distinguishable at a glance.
                # MOTION-01: what the user's body is doing, alongside what the camera sees.
                # `posture_confidence` travels with it deliberately — a caregiver reading
                # "sitting" needs to know whether that was measured or inferred.
                "motion_state": self.last_motion_state,
                "latency_budget_ms": LAP_BUDGET_MS,
                "latency_budget_breaches": self.latency_budget_breaches,
                # AUDIO-02: whether guidance is actually reaching the phone. A caregiver watching
                # this screen is the only person who can notice that the user has stopped being
                # spoken to; the user cannot.
                "phone_audio": self.tts_mixer.phone_audio_client.status(),
                "audio_output_target": self.tts_mixer.audio_output_target,
                # S3: was hardcoded 87.5. The dashboard's battery tile is how a caregiver knows
                # the device is about to die mid-walk, and it was a constant — it read 87.5%
                # whether the pack was full or at 3%. Reads the real cell, cached by the heartbeat
                # loop so the frame path never pays for a psutil syscall at 30 fps.
                # ADMIN-02: whose battery, stated. This is the 30 fps publisher, so it is the
                # value the caregiver app and dashboard almost always end up showing — the
                # heartbeat's phone override at 0.5 Hz was being overwritten by this one on the
                # very next frame, which is why labelling only the heartbeat fixed nothing.
                "battery": _battery_pct,
                "battery_source": _battery_src,
                # ADMIN-03: the caregiver's map must not depend on the governance tier being up.
                #
                # `gps` used to be attached in exactly ONE place — inside rust_heartbeat_loop,
                # after that loop had successfully written to the Rust daemon. So the guardian
                # app's location feed silently required a THIRD process, unrelated to it, to be
                # alive: with Rust down the app opened the socket, reported "Connected", received
                # a healthy stream of system_log and audio_spectrogram frames, and never got one
                # position for as long as it was left running. That is the reported "connected on
                # the same Wi-Fi but no location", and it is indistinguishable from the phone
                # having no GNSS fix, which is the other reason the map can be empty.
                #
                # The position comes from the phone, is held on this object, and has nothing to do
                # with governance. Publishing it on the frame path as well means the map keeps
                # working when Rust is down, restarting, or has dropped its link — and the
                # heartbeat's copy stays as it was, because Rust genuinely does read those flat
                # latitude/longitude keys.
                **({"gps": dict(self.last_gps_fix)} if self.last_gps_fix else {}),
                "cognitive_load": cognitive_load,
                # PHONE BRIDGE: frame age and source belong on the dashboard because they are the
                # two things that silently invalidate every distance on screen. `derived`
                # intrinsics are surfaced for the same reason (spec failure-mode table).
                "frame_age_ms": round(frame_age_s * 1000.0, 1),
                "vision_source": self.vision_sources.active,
                "intrinsics_derived": bool(
                    getattr(self.vision_sources.current(), "intrinsics", None)
                    and self.vision_sources.current().intrinsics.derived
                ),
                # The rest of what decides whether this session's numbers can be believed:
                # whether intrinsics exist at all, whether the camera and IMU share a clock, how
                # far the head has turned since the frame was taken, and whether the stream has
                # gone quiet. Absent (null) when the phone is not the active source, rather than
                # zero — a caregiver reading 0 ms of head motion should not see it for a webcam.
                "phone_bridge": (self.phone_source().status()
                                 if self.phone_source() is not None else None),
                "head_yaw_correction_deg": (round(self.last_head_yaw_delta_deg, 1)
                                            if self.phone_source() is not None else None),
                "cognitive_agents": {
                    # These four tiles used to report placeholder text. They now reflect the
                    # actual state of the four agents wired into this frame.
                    "shadow_evaluator": {
                        "name": "Shadow Evaluator",
                        "status": ("VETO: " + shadow_verdict["severity"]) if not shadow_verdict["approved"] else "Monitoring",
                        "state": "warning" if not shadow_verdict["approved"] else "active",
                    },
                    "temporal_planner": {
                        "name": "Temporal Planner",
                        "status": (f"Step: {self.planner.current_step()['action']} "
                                   f"{self.planner.current_step()['target']}")
                                  if self.planner.current_step() else f"Routing: {proposed_action[:20]}",
                        "state": "active",
                    },
                    "symbiotic_hitl": {
                        "name": "Symbiotic HITL",
                        "status": (hitl_request[:48] if hitl_request
                                   else ("Caregiver paused" if self.assistance_paused
                                         else "Conditions nominal")),
                        "state": "warning" if (hitl_request or self.assistance_paused) else "active",
                    },
                    "social_dynamics": {
                        "name": "Social Dynamics",
                        "status": social_cue[:48] if social_cue else "Idle",
                        "state": "active" if social_cue else "",
                    },
                }
            }
        }
        
        if cpp_detections:
            telemetry_dict["data"]["label"] = cpp_detections[0].get("label", "Unknown")
        if 'ttc' in locals():
            telemetry_dict["data"]["julia_physics"] = {"critical_threat_flag": locals().get('is_critical', False), "ttc_seconds": locals().get('ttc', 99)}
            
        return f"Frame C++ Processed | Action: {action_decision} | Pan: {pan_info} | Detections: {len(cpp_detections)}", blurred_bytes, telemetry_dict

manager = ConnectionManager()

@app.websocket("/ws/stream")
async def websocket_endpoint(websocket: WebSocket, token: str = None):
    expected_key = os.environ.get("DASHBOARD_API_KEY")
    if not expected_key or token != expected_key:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
        
    await manager.connect(websocket)
    try:
        while True:
            # Receive binary frame data from client camera
            data = await websocket.receive_bytes()
            
            # Process frame through Polyglot pipeline
            result, blurred_bytes, telemetry_dict = await manager.process_video_frame(data)
            
            # VIDEO-06: binary, not base64-in-JSON. See ConnectionManager.broadcast_frame.
            await manager.broadcast_frame(blurred_bytes)
            
            # Broadcast telemetry data
            if telemetry_dict:
                await manager.broadcast_telemetry(json.dumps(telemetry_dict))
            
            # Send TTS or Haptic instructions back to the client
            await websocket.send_text(f"Action: {result}")
            
    except WebSocketDisconnect:
        pass
    except Exception as e:
        # Deep-scan fix: this except clause only ever matched WebSocketDisconnect. Any other
        # exception from receive_bytes()/send_text() (protocol errors, connection resets,
        # timeouts — starlette/websockets raise several exception types here, not just this one)
        # propagated straight out of the handler, skipping manager.disconnect() entirely. The
        # socket was already dead, but its entry in active_connections lived on forever — a slow
        # leak in active_connections on a process meant to run for hours, and every later
        # broadcast_telemetry() call would keep trying to write to it (harmlessly caught there,
        # but wasted work every frame for the rest of the process lifetime).
        logger.error(f"[/ws/stream] Unexpected error, closing connection: {type(e).__name__}: {e}", exc_info=True)
    finally:
        manager.disconnect(websocket)


@app.websocket("/ws/telemetry")
async def websocket_telemetry_endpoint(websocket: WebSocket, token: str = None):
    expected_key = os.environ.get("DASHBOARD_API_KEY")
    if not expected_key or token != expected_key:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
        
    await manager.connect_telemetry(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.error(f"[/ws/telemetry] Unexpected error, closing connection: {type(e).__name__}: {e}", exc_info=True)
    finally:
        manager.disconnect_telemetry(websocket)

@app.get("/api/audio/status", dependencies=[Depends(verify_api_key)])
async def audio_status():
    """AUDIO-02/08. Whether spoken guidance is actually reaching the phone.

    This is the one piece of system state whose failure the user cannot report: a blind user who
    stops being warned about obstacles has no way to know whether the system decided there was
    nothing to say or whether the audio channel died. Every layer below deliberately fails quietly
    — `PhoneAudioClient.send_clip` returns False rather than raising, because a phone reconnecting
    mid-walk is expected and an exception on the TTS worker thread would be worse than a dropped
    utterance — so "quiet" and "broken" are indistinguishable from the outside without this.

    Read by `tools/audio_loopback_check.py` and rendered on the dashboard's health strip. Not
    gated behind a debug flag: an operator needs this during a normal walk, not only when
    investigating.
    """
    mixer = manager.tts_mixer
    status = mixer.phone_audio_client.status()
    return {
        "audio_output_target": mixer.audio_output_target,
        "phone_audio": status,
        # The three ways this can be broken while every process reports healthy, in the order
        # they are worth checking. Returned as data rather than left in a runbook so the
        # diagnostic tool can print them verbatim and they cannot drift out of sync with the code.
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


def _laptop_playback_available() -> bool:
    """Whether pydub can actually make a sound on THIS machine.

    pydub's `play()` needs simpleaudio or a command-line player (ffplay/avplay/aplay) on PATH, and
    when it has neither it raises — which the TTS worker catches and logs (AUDIO-06). Reported
    here because it changes what a `connected: false` above means: with laptop playback also
    unavailable, the user is receiving no guidance at all from any output, which is a different
    severity of problem from "the phone is down but the laptop is still speaking".
    """
    import shutil
    try:
        import simpleaudio  # noqa: F401
        return True
    except Exception:
        pass
    return any(shutil.which(player) for player in ("ffplay", "avplay", "aplay", "ffmpeg"))


@app.get("/api/honesty_status")
async def honesty_status():
    import json
    import os
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    features_path = os.path.join(base_dir, "features.json")
    try:
        with open(features_path, "r") as f:
            data = json.load(f)
            return {"status": "success", "features": data}
    except Exception as e:
        return {"status": "error", "message": str(e)}

# Example endpoint to trigger slow cognitive vision via Voice command
@app.post("/trigger_vqa", dependencies=[Depends(verify_api_key)])
async def trigger_vqa(mode: str, args: str = ""):
    manager.vqa_mode = mode
    manager.expected_medication = args
    return {"status": f"VQA Cognitive Mode '{mode}' Armed for next frame."}

class EmergencyDispatch(BaseModel):
    alert_type: str
    confidence_score: float
    user_id: str

@app.post("/api/emergency_dispatch", dependencies=[Depends(verify_api_key)])
async def emergency_dispatch(payload: EmergencyDispatch):
    print(f"[EMERGENCY DISPATCH] Alert Type: {payload.alert_type}, User: {payload.user_id}, Confidence: {payload.confidence_score}")
    
    # Caregiver Dashboard Override Logic
    if payload.alert_type == "CAREGIVER_HALT":
        manager.assistance_paused = True
        manager.tts_mixer.play_spatial_audio("Caregiver override. Remote halt received. Routine guidance paused, but critical alerts remain active.")
        return {"status": "Routine guidance paused — critical alerts remain active", "sms_status": "Not required"}
    elif payload.alert_type == "CAREGIVER_RESUME":
        manager.assistance_paused = False
        manager.tts_mixer.play_spatial_audio("Caregiver override lifted. Resuming normal assistance.")
        return {"status": "Assistance resumed", "sms_status": "Not required"}
    elif payload.alert_type == "CAREGIVER_AUDIO_INIT":
        manager.tts_mixer.play_spatial_audio("Two-way audio connected. Connecting caregiver...")
        return {"status": "Two-way audio connected", "sms_status": "Not required"}
    elif payload.alert_type == "CAREGIVER_SAFE_HAVEN_ROUTE":
        manager.tts_mixer.play_spatial_audio("Caregiver override. Routing to nearest safe haven immediately.")
        # Trigger routing engine explicitly here (simulated)
        return {"status": "Routing user to Safe Haven", "sms_status": "Not required"}
        
    manager.tts_mixer.play_spatial_audio(f"EMERGENCY. SOS Dispatch triggered. Alert type: {payload.alert_type}.")
    
    # Twilio SMS dispatch
    sms_status = "Skipped (Twilio not configured)"
    if twilio_configured:
        try:
            msg_body = (f"BLIND ASSISTANT SOS: {payload.alert_type}\n"
                        f"Confidence: {payload.confidence_score}\n"
                        f"User: {payload.user_id}")
            message = twilio_client.messages.create(
                body=msg_body,
                from_=TWILIO_FROM_NUMBER,
                to=EMERGENCY_CONTACT_NUMBER
            )
            print(f"[SOS DISPATCH] SMS sent via Twilio. SID: {message.sid}")
            sms_status = "Sent via Twilio"
        except Exception as e:
            print(f"[SOS DISPATCH ERROR] Twilio failed: {e}")
            sms_status = f"Failed ({e})"
    else:
        print("[SOS DISPATCH WARNING] Twilio credentials missing. SMS NOT SENT. (See SC-01)")
        
    return {"status": "Emergency dispatch received", "sms_status": sms_status}

@app.post("/api/end_trip", dependencies=[Depends(verify_api_key)])
async def end_trip():
    # 1. Get raw logs from rag
    all_docs = manager.rag_orchestrator.memory_collection.get()
    raw_logs = all_docs.get("documents", [])
    
    # Use the most recent logs to avoid overloading context
    recent_logs = raw_logs[-30:] if raw_logs else []
    
    # 2. Get Wisdom and Debrief
    wisdom = memory_consolidation.consolidate_daily_memories(recent_logs)
    debrief = memory_consolidation.post_trip_spatial_debriefing(recent_logs)
    
    return {"wisdom": wisdom, "debrief": debrief}

@app.post("/api/memory_cleanup", dependencies=[Depends(verify_api_key)])
async def memory_cleanup():
    manager.rag_orchestrator.forgetting_curve_cleanup()
    return {"status": "Memory forgetting curve cleanup triggered."}

class LanguageConfig(BaseModel):
    lang: str

@app.post("/api/set_language", dependencies=[Depends(verify_api_key)])
async def set_language(payload: LanguageConfig):
    """Feature 76: Multilingual Indic TTS.

    The request is normalised through TTSMixer's supported-language map rather than stored raw.
    An unrecognised code used to be written straight to `preferred_language`, and gTTS then threw
    on every subsequent utterance — a typo in the dashboard silently took the voice channel down.
    Unknown codes now fall back to English and the response says so.
    """
    requested = str(payload.lang).strip().lower()
    resolved = TTSMixer.resolve_language(payload.lang)
    manager.preferred_language = resolved
    name = TTSMixer.INDIC_LANGUAGES.get(resolved, resolved)

    # Only report a fallback when resolution actually failed. Comparing `resolved != requested`
    # flagged every by-name request ("Hindi" -> "hi") as unsupported while happily switching to
    # it — a correct switch reported as an error.
    recognised = (resolved != "en") or requested in ("en", "english")
    if not recognised:
        return {"status": f"'{payload.lang}' is not supported; falling back to {name}.",
                "lang": resolved, "supported": TTSMixer.INDIC_LANGUAGES}
    return {"status": f"Language switched to {name}", "lang": resolved}

class VoiceProfileConfig(BaseModel):
    gender: str = None
    rate: int = None
    verbosity: str = None

@app.post("/api/set_voice_profile", dependencies=[Depends(verify_api_key)])
async def set_voice_profile(payload: VoiceProfileConfig):
    """Feature-request addition, alongside /api/set_language: voice/rate/verbosity as a
    settable profile, mirroring set_language's shape (a REST route the dashboard and the voice
    front-end both call through — see voice_query's dispatcher below for the voice path) so a
    caller gets the exact same validated status either way rather than two different rules.
    """
    result = manager.tts_mixer.set_voice_profile(
        gender=payload.gender, rate=payload.rate, verbosity=payload.verbosity
    )
    if not result["applied"] and result["warnings"]:
        return {"status": "; ".join(result["warnings"]), **result}
    parts = [f"{k}={v}" for k, v in result["applied"].items()]
    status = f"Voice profile updated: {', '.join(parts)}." if parts else "No changes requested."
    if result["warnings"]:
        status += " " + " ".join(result["warnings"])
    return {"status": status, **result}

g_privacy_mode = False
g_privacy_notified = False

class VoiceQuery(BaseModel):
    query: str

# VOICE-05. The spoken settings menu (PART 5).
#
# Every property here is one the CURRENT backend genuinely exposes. pyttsx3's SAPI5 driver has
# `rate`, `volume` and `voice`; `verbosity` is ours, applied in apply_military_compression rather
# than on the engine. **Pitch is deliberately absent** — SAPI5 never exposed a pitch property to
# pyttsx3, and later pyttsx3 versions dropped it entirely because it was unreliable across
# drivers. A setting that silently does nothing is worse than one that says it is unavailable, so
# asking for pitch gets an honest refusal rather than a cheerful confirmation.
_SPEED_WPM = {"slow": 110, "normal": 150, "fast": 200}


# VOICE-06. Relative and absolute voice-setting commands.
#
# Every branch below ends in a real engine call and reports what actually happened. `set_voice_
# profile` and `set_volume` both return whether they applied, and a failure is spoken as a
# failure — the standing rule in this codebase is that a setting which silently does nothing is
# worse than one that says it is unavailable.
_SPEED_STEP_WPM = 30


def _try_voice_setting(cmd: str) -> "str | None":
    """Handle a voice-setting command, or return None if this was not one."""
    mixer = manager.tts_mixer

    # --- pitch: honestly unsupported ---------------------------------------------------------
    # Probed on this machine: pyttsx3's SAPI5Driver raises KeyError('unknown property pitch').
    # Saying "done" here would be the exact class of lie this project has a standing rule against.
    if "pitch" in cmd:
        return ("Pitch is not something the speech engine on this system can change. "
                "I can change my speed, my volume, or my voice.")

    # "tone" is genuinely ambiguous - people mean pitch, volume or voice by it. Ask rather than
    # guess, unless they said something that disambiguates it in the same breath.
    if "tone" in cmd and not any(k in cmd for k in ("loud", "quiet", "volume", "fast", "slow",
                                                    "voice", "speed")):
        return "Do you mean louder, faster, or a different voice?"

    # --- speech rate ---------------------------------------------------------------------------
    _speed_words = ("speech speed", "speaking speed", "speech rate", "speak ", "talk ",
                    "your voice faster", "your voice slower")
    _is_speed = any(k in cmd for k in _speed_words) or "speed" in cmd
    if _is_speed or ("faster" in cmd or "slower" in cmd):
        base = mixer.base_speech_rate
        if "normal" in cmd or "default" in cmd:
            target = _SPEED_WPM["normal"]
            word = "normal"
        elif any(k in cmd for k in ("faster", "quicker", "increase", "speed up", "fast")):
            target, word = base + _SPEED_STEP_WPM, "faster"
        elif any(k in cmd for k in ("slower", "slow", "decrease", "reduce", "slow down")):
            target, word = base - _SPEED_STEP_WPM, "slower"
        else:
            return assistant_state.SETTINGS_SPEED_TEXT
        res = mixer.set_voice_profile(rate=target)
        if "rate" not in res.get("applied", {}):
            return "I could not change my speaking speed."
        applied = res["applied"]["rate"]
        if word == "normal":
            return "Speech speed is now normal."
        # Report the clamp honestly rather than claiming a change that did not happen.
        if applied == base:
            return f"I am already speaking as {word} as I can."
        return f"Speech speed has been {'increased' if word == 'faster' else 'decreased'}."

    # --- volume --------------------------------------------------------------------------------
    if any(k in cmd for k in ("volume", "louder", "quieter", "softer")):
        base = mixer.base_volume
        pct = re.search(r"(\d{1,3})\s*(?:percent|%)", cmd)
        if pct:
            target = max(0.0, min(1.0, int(pct.group(1)) / 100.0))
            word = "set"
        elif any(k in cmd for k in ("louder", "increase", "up", "raise", "loud")):
            target, word = min(1.0, base + 0.15), "increased"
        elif any(k in cmd for k in ("quieter", "softer", "decrease", "down", "lower", "quiet")):
            target, word = max(0.0, base - 0.15), "decreased"
        else:
            return "Do you want the volume louder or quieter?"
        if not mixer.set_volume(target):
            return "I could not change my volume on this speech engine."
        if word == "set":
            return f"Volume set to {int(round(target * 100))} percent."
        if abs(target - base) < 1e-6:
            return f"My volume is already as {'loud' if word == 'increased' else 'quiet'} as it goes."
        return f"Volume has been {word}."

    # --- voice selection -----------------------------------------------------------------------
    # A bare voice NAME is a voice command on its own — "use Zira" contains no other keyword, and
    # without this it fell through to the generative catch-all, which answered it as a question
    # about the scene ("Yes, I detect use Zira in the scene.").
    names = _installed_voice_names()
    _named_voice = next(
        (n for n in names if n.lower() in cmd.split() or f"use {n.lower()}" in cmd), None)
    if _named_voice or ("voice" in cmd and any(
            k in cmd for k in ("change", "different", "another", "switch", "use ", "set "))):
        if _named_voice:
            res = mixer.set_voice_profile(gender=_gender_of(_named_voice))
            # Check `applied`, not `warnings`: set_voice_profile emits an informational gTTS note
            # for EVERY gender request ("one voice per language in the free tier"), which is not a
            # failure — it only means the change does not affect Indic speech.
            if "gender" not in res.get("applied", {}):
                return f"I could not switch voice. {(res.get('warnings') or ['Unavailable.'])[0]}"
            return f"Voice changed to {_named_voice}."
        for n in names:
            if n.lower().split()[-1] in cmd or n.lower() in cmd:
                res = mixer.set_voice_profile(gender=_gender_of(n))
                if res.get("warnings"):
                    return f"I could not switch voice. {res['warnings'][0]}"
                return f"Voice changed to {n}."
        for g in ("male", "female"):
            if g in cmd:
                res = mixer.set_voice_profile(gender=g)
                if "gender" not in res.get("applied", {}):
                    return f"I could not switch voice. {(res.get('warnings') or ['Unavailable.'])[0]}"
                return f"Voice set to {g}."
        if names:
            return "I can use " + " or ".join(names) + ". Which would you like?"
        return "I could not find any other voices installed on this system."

    return None


def _installed_voice_names() -> list:
    """The voices ACTUALLY installed, asked of the engine. Never a hardcoded list — a voice that
    is not present would be offered and then fail to apply."""
    try:
        engine = manager.tts_mixer.offline_engine
        if not engine:
            return []
        out = []
        for v in (engine.getProperty("voices") or []):
            # "Microsoft David Desktop - English (United States)" -> "David"
            parts = str(v.name).replace("Microsoft", "").strip().split()
            if parts:
                out.append(parts[0])
        return out
    except Exception:
        return []


def _gender_of(voice_name: str) -> str:
    """Map an installed voice name onto the gender selector set_voice_profile already takes,
    rather than adding a second voice-selection mechanism beside it."""
    return "female" if voice_name.lower() in ("zira", "hazel", "eva", "susan") else "male"


def _handle_settings_answer(cmd: str) -> str:
    """One turn of the settings conversation. Returns what to say."""
    global _settings_pending
    pending = globals().get("_settings_pending", "")

    if any(k in cmd for k in ("cancel", "never mind", "nothing", "exit", "done")):
        _settings_pending = ""
        _assistant.command_done()
        return "Alright, leaving settings."

    # Pitch, asked for by name. Answered honestly.
    if "pitch" in cmd or "tone" in cmd:
        return ("Pitch is not supported by the speech engine on this system. "
                "I can change speed, voice, or volume.")

    if not pending:
        if "speed" in cmd or "rate" in cmd or "fast" in cmd or "slow" in cmd:
            _settings_pending = "speed"
            # "make it fast" answers both questions at once.
            for word in _SPEED_WPM:
                if word in cmd:
                    return _apply_speed(word)
            return assistant_state.SETTINGS_SPEED_TEXT
        if "voice" in cmd:
            _settings_pending = "voice"
            return "Choose a male or a female voice."
        if "volume" in cmd:
            _settings_pending = "volume"
            return "Choose quiet, normal, or loud."
        if "brief" in cmd or "verbos" in cmd or "detail" in cmd:
            mode = "concise" if "brief" in cmd or "concise" in cmd else "descriptive"
            manager.tts_mixer.set_voice_profile(verbosity=mode)
            _assistant.command_done()
            return f"I will be {'brief' if mode == 'concise' else 'more descriptive'}."
        return assistant_state.SETTINGS_OPEN_TEXT

    if pending == "speed":
        for word in _SPEED_WPM:
            if word in cmd:
                return _apply_speed(word)
        return assistant_state.SETTINGS_SPEED_TEXT

    if pending == "voice":
        for g in ("male", "female"):
            if g in cmd:
                res = manager.tts_mixer.set_voice_profile(gender=g)
                _settings_pending = ""
                _assistant.command_done()
                if "gender" not in res.get("applied", {}):
                    return f"I could not change the voice. {(res.get('warnings') or ['Unavailable.'])[0]}"
                return f"Voice set to {g}."
        return "Choose a male or a female voice."

    if pending == "volume":
        level = {"quiet": 0.4, "normal": 0.8, "loud": 1.0}
        for word, val in level.items():
            if word in cmd:
                ok = manager.tts_mixer.set_volume(val) if hasattr(
                    manager.tts_mixer, "set_volume") else False
                _settings_pending = ""
                _assistant.command_done()
                return (f"Volume set to {word}." if ok else
                        "Volume is not adjustable on this speech engine.")
        return "Choose quiet, normal, or loud."

    _settings_pending = ""
    return assistant_state.NOT_UNDERSTOOD_TEXT


def _apply_speed(word: str) -> str:
    global _settings_pending
    wpm = _SPEED_WPM[word]
    res = manager.tts_mixer.set_voice_profile(rate=wpm)
    _settings_pending = ""
    _assistant.command_done()
    if "rate" not in res.get("applied", {}):
        return f"I could not change the speed. {(res.get('warnings') or ['Unavailable.'])[0]}"
    return f"Speech speed set to {word}."


_settings_pending = ""


def _live_session_id() -> "str | None":
    """The phone's own session uuid, so admin, dashboard and engine agree on WHOSE data this is.

    Reads it from the active vision source rather than minting a second identifier — the phone
    already stamps one into its type-6 session header and that is the source of truth.
    """
    try:
        src = manager.vision_sources.current()
        return getattr(src, "_session_uuid", None) if src else None
    except Exception:
        return None


def _device_heading_deg() -> "float | None":
    """The device's heading, or None. NEVER a default.

    ADMIN-05: an invented heading rotates the operator's entire scene, which is the single most
    misleading thing this view could do. If the phone did not report orientation, the client draws
    the scene in the camera's own frame and says so.
    """
    # Genuinely available, and only from the phone: Android's fused rotation vector is carried on
    # every frame as `rotation_quaternion`, and `quaternion_yaw_deg` is the same conversion the
    # spatial-audio azimuth correction already uses. Reusing it rather than adding a second
    # orientation path — and returning None the moment the phone has not supplied one.
    q = getattr(manager, "last_frame_rotation_q", None)
    if q is None:
        return None
    try:
        return float(vision_source.quaternion_yaw_deg(q))
    except Exception:
        return None


class GuidanceRequest(BaseModel):
    """ADMIN-06. A STRUCTURED remote instruction. There is deliberately no free-text field:
    arbitrary operator text reaching a speech engine pointed at a blind pedestrian is a remote
    code execution problem wearing a different hat."""
    type: str
    session_id: "str | None" = None
    command_id: "str | None" = None
    direction_deg: "float | None" = None
    distance_m: "float | None" = None
    ttl_s: float = guidance.DEFAULT_TTL_S
    operator: "str | None" = None


@app.post("/api/guidance", dependencies=[Depends(verify_api_key)])
async def submit_guidance(req: GuidanceRequest):
    """ADMIN-06. An operator REQUESTS; local perception decides.

    The operator is looking at a feed that is at best ~100 ms old over a link that may be much
    worse, and cannot see what the depth model sees on THIS frame. So the answer to "may the user
    be told to move right" is never the operator's to give. If perception disagrees it wins, the
    user is told to stop instead, and the operator is told they were overridden.

    Non-blocking with respect to the frame path: it reads the last published detections and
    enqueues speech through the same arbiter every other utterance goes through. It takes no lock
    and perception never waits on it.
    """
    now = time.time()
    cmd, err = guidance.parse_command(req.model_dump(), session_id=_live_session_id(), now=now)
    if err:
        logger.warning(f"[GUIDANCE] rejected: {err}")
        return {"outcome": guidance.REJECTED, "reason": err, "command_id": req.command_id}

    result = _guidance.submit(cmd, _last_detections, now=now, session_id=_live_session_id())
    logger.info(f"[GUIDANCE] {result['outcome'].upper()} id={result['command_id']} "
                f"type={cmd.type} reason={result['reason']}")

    if result.get("speak"):
        # A safety override speaks at critical urgency so it clears the queue; an accepted
        # instruction is INTERACTION, which cannot outrank a local hazard warning.
        _override = result["outcome"] == guidance.SAFETY_OVERRIDE
        manager.tts_mixer.generate_speech(
            result["speak"],
            urgency=5 if _override else 2,
            kind=speech_arbiter.CRITICAL if _override else speech_arbiter.INTERACTION)

    await manager.broadcast_telemetry(json.dumps({
        "type": "guidance_status", "data": {**result, "session_id": _live_session_id()}}))
    return result


@app.get("/api/guidance/status", dependencies=[Depends(verify_api_key)])
def guidance_status():
    return _guidance.status(time.time())


@app.get("/api/spatial", dependencies=[Depends(verify_api_key)])
def spatial_snapshot():
    """ADMIN-05. The current aerial scene, for a client that wants to poll rather than subscribe.

    Empty rather than fabricated when no frame has been processed: an operator must be able to
    tell "nothing is there" from "nothing has been seen yet".
    """
    return _last_spatial or {"schema": spatial_state.SPATIAL_SCHEMA_VERSION,
                             "objects": [], "source_frame_id": None,
                             "session_id": _live_session_id(), "age_ms": None}


@app.get("/api/voice/state", dependencies=[Depends(verify_api_key)])
def voice_state():
    """VOICE-03. Is the assistant currently waiting for the user to answer something?

    `mic_listener` calls this on the one path where it would otherwise DISCARD an utterance for
    carrying no wake phrase. That discard is what made the assistant deaf to the answers to its
    own questions — it would ask "Do you want to register them?" and then drop the "yes".

    `holds_floor` deliberately ORs two sources rather than trusting one. `_face_dialogue` has
    owned the registration conversation (and its own 30 tests) since long before the state machine
    existed, and it remains the authority on whether IT is waiting. The state machine covers the
    startup menu, wake-word commands and settings. Requiring the two to be kept in perfect sync
    would introduce exactly the class of bug this endpoint exists to fix, so instead either one
    saying "I am waiting" is enough.
    """
    snap = _assistant.snapshot()
    snap["face_dialogue_awaiting"] = _face_dialogue.awaiting_answer
    snap["holds_floor"] = bool(snap["holds_floor"] or snap["face_dialogue_awaiting"])
    return snap


@app.post("/api/voice_query", dependencies=[Depends(verify_api_key)])
async def voice_query(payload: VoiceQuery):
    global g_privacy_mode
    query_lower = payload.query.lower()
    response_text = ""
    
    # FACE-02: a registration dialogue in progress owns the next utterance.
    #
    # FIRST in this chain, ahead of even the wake acknowledgement, because the answers it expects
    # are ordinary words — "yes", "Priya" — that every branch below would happily misread. "no"
    # reaching the generative catch-all would have the assistant answer a question the user was
    # not asking, and the person they were introducing would never be registered.
    #
    # It only claims the utterance while it is actually holding the floor: `handle_utterance`
    # returns consumed=False once the offer has lapsed or been answered, and the request then
    # falls through to the normal dispatcher untouched.
    if _face_dialogue.awaiting_answer:
        consumed, reply, name = _face_dialogue.handle_utterance(payload.query)
        if consumed:
            # VOICE-03: keep the state machine in step with the dialogue that actually owns this
            # conversation, so `holds_floor` closes when the conversation does.
            if name:
                _assistant.registration_finished()
            elif reply == face_registration.PROMPT_NAME:
                _assistant.registration_confirmed()
            elif reply == face_registration.REPLY_CANCELLED:
                _assistant.registration_finished()
            if name:
                frame = _face_dialogue.pending_frame_jpeg
                ok = await _enrol_face(frame, name) if frame else False
                reply = _face_dialogue.enrolment_done(name, ok)
            # FACE-04: the whole conversation is INTERACTION — "What is their name?" being
            # dropped strands the user mid-dialogue exactly as losing the opening question does.
            manager.tts_mixer.generate_speech(reply, urgency=2,
                                              kind=speech_arbiter.INTERACTION)
            manager.xai.log_reasoning("Face registration dialogue", reply)
            return {"response": reply}

    # FACE-05: explicit "register this person", which bypasses the five-second dwell entirely.
    #
    # The automatic dwell exists because a blind user cannot see who walked in. It is not the only
    # way a person should be able to ask, and making them wait five seconds after saying the words
    # out loud would be absurd. Placed ahead of the generic router because "register this person"
    # would otherwise reach the generative catch-all and be answered as a question.
    _q = query_lower.strip().strip(".!?")
    if any(k in _q for k in ("register this person", "register this guy", "remember this person",
                             "recognize this person", "recognise this person",
                             "register them", "who is this")):
        _n_faces = _face_dialogue.last_face_count
        if _n_faces == 0:
            response_text = face_registration.REPLY_NO_FACE
        elif _n_faces >= face_registration.MULTI_FACE_PAUSE_AT:
            # Do NOT pick one at random. The user cannot see which face was chosen, so a wrong
            # guess enrols a stranger under the name of someone they meant.
            response_text = face_registration.REPLY_MULTI_MANUAL
        else:
            _face_dialogue.request_manual_registration()
            _assistant.ask_registration()
            response_text = "Alright. What should I call this person?"
            # Skip straight to the name: the user has already given consent by asking.
            _face_dialogue.state = face_registration.AWAITING_NAME
            _face_dialogue._asked_at = _face_dialogue._clock()
        logger.info(f"[VOICE_SM] MANUAL_REGISTRATION faces={_n_faces} STATE={_assistant.state}")
        manager.tts_mixer.generate_speech(response_text, urgency=2,
                                          kind=speech_arbiter.INTERACTION)
        return {"response": response_text, "state": _assistant.state,
                "faces_visible": _n_faces}

    # VOICE-06: natural-language voice settings, spoken the way people actually say them.
    _voice_reply = _try_voice_setting(_q)
    if _voice_reply is not None:
        logger.info(f"[VOICE_SM] VOICE_SETTING cmd={_q!r} reply={_voice_reply!r}")
        manager.tts_mixer.generate_speech(_voice_reply, urgency=2,
                                          kind=speech_arbiter.INTERACTION)
        return {"response": _voice_reply, "state": _assistant.state}

    # VOICE-05: the startup menu and the navigation/settings/help commands (PART 4).
    #
    # Placed immediately after the face dialogue and ahead of every other branch for the same
    # reason that one is first: these are short, ordinary words ("start", "no", "fast") that the
    # generative catch-all at the bottom would happily answer as though they were questions.
    _cmd = query_lower.strip().strip(".!?")
    if any(k in _cmd for k in ("start navigation", "begin navigation", "navigate",
                               "start walking")) or _cmd in ("start", "go", "begin"):
        if _assistant.navigation_running:
            response_text = assistant_state.NAV_ALREADY_TEXT
        else:
            _assistant.start_navigation()
            response_text = assistant_state.NAV_STARTED_TEXT
        logger.info(f"[VOICE_SM] ACTION=start_navigation STATE={_assistant.state}")
        manager.tts_mixer.generate_speech(response_text, urgency=2,
                                          kind=speech_arbiter.INTERACTION)
        return {"response": response_text, "state": _assistant.state}

    elif any(k in _cmd for k in ("stop navigation", "pause navigation", "stop navigating")):
        _assistant.stop_navigation()
        response_text = "Navigation stopped. Say start navigation when you are ready."
        logger.info(f"[VOICE_SM] ACTION=stop_navigation STATE={_assistant.state}")
        manager.tts_mixer.generate_speech(response_text, urgency=2,
                                          kind=speech_arbiter.INTERACTION)
        return {"response": response_text, "state": _assistant.state}

    elif any(k in _cmd for k in ("change settings", "open settings", "settings",
                                 "voice settings")):
        _assistant.open_settings()
        response_text = assistant_state.SETTINGS_OPEN_TEXT
        logger.info(f"[VOICE_SM] ACTION=open_settings STATE={_assistant.state}")
        manager.tts_mixer.generate_speech(response_text, urgency=2,
                                          kind=speech_arbiter.INTERACTION)
        return {"response": response_text, "state": _assistant.state}

    elif any(k in _cmd for k in ("what can you do", "what commands", "help me",
                                 "available commands")) or _cmd == "help":
        response_text = assistant_state.HELP_TEXT
        logger.info(f"[VOICE_SM] ACTION=help STATE={_assistant.state}")
        manager.tts_mixer.generate_speech(response_text, urgency=2,
                                          kind=speech_arbiter.INTERACTION)
        return {"response": response_text, "state": _assistant.state}

    # In the settings menu, a bare "speech speed" / "slow" / "fast" is an answer, not a query.
    elif _assistant.state == assistant_state.SETTINGS_MENU:
        _reply = _handle_settings_answer(_cmd)
        logger.info(f"[VOICE_SM] ACTION=settings_answer STATE={_assistant.state} reply={_reply!r}")
        manager.tts_mixer.generate_speech(_reply, urgency=2, kind=speech_arbiter.INTERACTION)
        return {"response": _reply, "state": _assistant.state}

    if "enable privacy mode" in query_lower:
        g_privacy_mode = True
        response_text = "Enabling Local-Only Privacy Mode."
        secret = os.environ["IPC_SECRET"]
        sock = std_socket.socket(std_socket.AF_INET, std_socket.SOCK_DGRAM)
        sock.sendto(f"AUTH {secret}|PRIVACY_ON".encode('utf-8'), ("127.0.0.1", 5557))
        sock.close()
    # VOICE-01: the wake acknowledgement. Handled FIRST so it can never reach the intent router's
    # generative catch-all, which would send "__wake_ack__" to an LLM and answer it.
    elif payload.query.strip() == "__wake_ack__":
        # VOICE-03: the wake phrase enters a real LISTENING state, it does not merely say a word
        # and carry on navigating. `holds_floor` is now true, so the command that follows is
        # dispatched by mic_listener whether or not the user repeats the wake phrase.
        _assistant.wake()
        response_text = assistant_state.ACK_TEXT
        logger.info(f"[VOICE_SM] WAKE_WORD_DETECTED -> LISTENING_STARTED "
                    f"STATE={_assistant.state} holds_floor={_assistant.holds_floor}")
    elif "disable privacy mode" in query_lower:
        g_privacy_mode = False
        response_text = "Disabling Privacy Mode."
        # Send UDP command to C++ immediately
        secret = os.environ["IPC_SECRET"]
        sock = std_socket.socket(std_socket.AF_INET, std_socket.SOCK_DGRAM)
        sock.sendto(f"AUTH {secret}|PRIVACY_OFF".encode('utf-8'), ("127.0.0.1", 5557))
        sock.close()
    # Feature-request addition: "100% voice-driven" settings — language, voice gender, speaking
    # rate, verbosity. Each reuses the exact same TTSMixer/manager methods the REST endpoints
    # above call, so a spoken command and a dashboard click produce identical, identically-
    # validated results rather than two parallel implementations that could drift apart.
    # Sequential elif like the rest of this dispatcher: a single utterance carrying two intents
    # at once ("switch to Hindi with a male voice") only acts on whichever branch matches first,
    # the same limitation every other branch here already has — not a new gap this introduces.
    elif any(phrase in query_lower for phrase in
             ("switch to", "change language to", "speak in", "set language to", "navigate in")) and \
            any(name.lower() in query_lower for name in TTSMixer.INDIC_LANGUAGES.values()):
        matched_name = next(
            (name for name in TTSMixer.INDIC_LANGUAGES.values() if name.lower() in query_lower),
            "English",
        )
        resolved = TTSMixer.resolve_language(matched_name)
        manager.preferred_language = resolved
        response_text = f"Language switched to {TTSMixer.INDIC_LANGUAGES.get(resolved, resolved)}."
    elif any(phrase in query_lower for phrase in
             ("male voice", "female voice", "use a male", "use a female",
              "switch to male", "switch to female")):
        gender = "female" if "female" in query_lower else "male"
        result = manager.tts_mixer.set_voice_profile(gender=gender)
        # Say so out loud if it didn't actually take effect — "Switching to a male voice" when
        # nothing changed is exactly the kind of confident-sounding-but-false response this
        # dispatcher should never produce, spoken or not.
        no_engine = any("saved and will take effect" in w for w in result["warnings"])
        if result["applied"] and not no_engine:
            response_text = f"Switching to a {gender} voice."
        elif result["applied"] and no_engine:
            response_text = f"No voice engine is active right now, so I've saved {gender} for later."
        else:
            response_text = "; ".join(result["warnings"]) or "Could not change voice."
    # SPEECH-02: speed and verbosity by voice.
    #
    # `set_voice_profile(gender, rate, verbosity)` already supported both; only gender was
    # reachable by speech, so a user could not change the one setting they are most likely to
    # want changed while walking. Adjusting by RELATIVE STEP rather than absolute value, because
    # "speak slower" is a thing a person says and "set rate to 130 words per minute" is not.
    #
    # There is deliberately no pitch or tone intent: pyttsx3's SAPI5 driver exposes no pitch
    # property at all (see set_voice_profile's docstring), so a "deeper voice" command could only
    # ever claim to have worked. Verbosity is what "tone" actually maps to here — how much the
    # assistant says — and that is real.
    elif any(phrase in query_lower for phrase in
             ("speak faster", "talk faster", "speed up", "faster please",
              "speak slower", "talk slower", "slow down", "slower please")):
        faster = any(w in query_lower for w in ("faster", "speed up"))
        # 20 wpm a step: perceptible immediately, and it takes several commands to reach an
        # unusable extreme rather than one careless one.
        step = 20 if faster else -20
        current = getattr(manager.tts_mixer, "base_speech_rate", 150)
        # Clamped to a range that stays intelligible at both ends. Below ~90 wpm speech drags
        # badly enough to be its own hazard; above ~260 it stops being parseable while walking,
        # which is the complaint SPEECH_RATE_WPM's default was lowered to address.
        target = max(90, min(260, int(current) + step))
        if target == current:
            response_text = ("That is already as fast as I go." if faster
                             else "That is already as slow as I go.")
        else:
            result = manager.tts_mixer.set_voice_profile(rate=target)
            if result["applied"]:
                response_text = "Speaking faster." if faster else "Speaking slower."
            else:
                response_text = "; ".join(result["warnings"]) or "Could not change my speed."
    elif any(phrase in query_lower for phrase in
             ("be brief", "be concise", "keep it short", "less detail", "shorter",
              "more detail", "be descriptive", "tell me more", "explain more")):
        concise = any(w in query_lower for w in
                      ("brief", "concise", "short", "less detail"))
        mode = "concise" if concise else "descriptive"
        result = manager.tts_mixer.set_voice_profile(verbosity=mode)
        if result["applied"]:
            response_text = ("I'll keep it short." if concise
                             else "I'll give you more detail.")
        else:
            response_text = "; ".join(result["warnings"]) or "Could not change how much I say."
    elif any(phrase in query_lower for phrase in
             ("speak faster", "speed up", "talk faster", "increase speed", "faster please")):
        new_rate = min(400, manager.tts_mixer.base_speech_rate + 40)
        result = manager.tts_mixer.set_voice_profile(rate=new_rate)
        no_engine = any("saved and will take effect" in w for w in result["warnings"])
        response_text = ("No voice engine is active right now, so the faster rate is saved for later."
                          if no_engine else "Speaking faster.")
    elif any(phrase in query_lower for phrase in
             ("speak slower", "slow down", "talk slower", "decrease speed", "slower please")):
        new_rate = max(80, manager.tts_mixer.base_speech_rate - 40)
        result = manager.tts_mixer.set_voice_profile(rate=new_rate)
        no_engine = any("saved and will take effect" in w for w in result["warnings"])
        response_text = ("No voice engine is active right now, so the slower rate is saved for later."
                          if no_engine else "Speaking slower.")
    elif any(phrase in query_lower for phrase in
             ("be concise", "concise mode", "keep it short", "be brief", "less detail")):
        manager.tts_mixer.set_voice_profile(verbosity="concise")
        response_text = "Switching to concise mode."
    elif any(phrase in query_lower for phrase in
             ("be descriptive", "descriptive mode", "more detail", "be more detailed")):
        manager.tts_mixer.set_voice_profile(verbosity="descriptive")
        response_text = "Switching to descriptive mode."
    elif "why" in query_lower:
        response_text = manager.xai.query_why()
    elif any(phrase in query_lower for phrase in
             ("how do you", "how does", "what can you", "explain yourself", "manual", "help me use")):
        # Feature 86: Interactive Voice Manual — the system teaches itself to the user.
        response_text = manager.rag_orchestrator.interactive_voice_manual(payload.query)
    elif " then " in query_lower and any(v in query_lower for v in ("go", "walk", "find", "get")):
        # Feature 96: a chained physical goal ("go to the kitchen then find my mug").
        steps = manager.planner.plan(payload.query)
        if steps:
            response_text = (f"Plan set: {len(steps)} steps. Starting with "
                             f"{steps[0]['action']} {steps[0]['target']}.")
        else:
            response_text = "I could not turn that into steps I can follow."
    elif "take me back" in query_lower or "waypoint" in query_lower:
        # Feature 116: walk the audio-tactile breadcrumb trail back.
        response_text = manager.routing_engine.bearing_to_waypoint((0.0, 0.0))["instruction"]
    elif "where" in query_lower:
        # Extract object name simply (assuming "Where is my X" or "Where is the X")
        words = query_lower.split()
        obj = words[-1].strip('?.') if words else "object"
        response_text = manager.rag_orchestrator.query_object(obj)
    elif "describe" in query_lower or "look like" in query_lower:
        # MOCK-02: describe what the camera ACTUALLY sees.
        #
        # This used to answer with a fixed list — ["modern room", "bright lighting", "furniture"] —
        # so a blind user asking "what does this look like?" got a confident description of a room
        # that was not the one they were standing in, whatever the camera was pointed at. A wrong
        # answer delivered fluently is worse than no answer, because there is no way for this user
        # to check it. If the pipeline has not produced a scene yet, say so.
        _cues = manager.last_visual_cues
        _cue_age = time.time() - manager.last_visual_cues_ts if manager.last_visual_cues_ts else None
        if _cues and _cue_age is not None and _cue_age < 10.0:
            response_text = manager.routing_engine.generative_aesthetic_description(_cues)
        else:
            response_text = ("I cannot describe the scene right now — the camera has not sent me "
                             "a recent view.")
    else:
        response_text = zero_shot_fallback_agent("Current environment", payload.query)
        
    print(f"[XAI Voice Response] {response_text}")
    # Play it out loud through the Windows audio device!
    manager.tts_mixer.play_spatial_audio(response_text)
    
    return {"response": response_text}

# =============================================================================
# BLUEPRINT PART 2 REST SURFACES
# The frame pipeline owns everything that must run continuously. The features below are
# user-initiated ("count my pills", "where is the Amul butter", "read me the manual") and are
# exposed as routes so the dashboard and the voice front-end share one implementation.
# Every route carries the same Bearer dependency as the rest of the API (SEC-04).
# =============================================================================


def _decode_b64_frame(image_b64: str):
    """Shared helper: base64 JPEG/PNG -> BGR ndarray, or None if it will not decode."""
    if not image_b64:
        return None
    try:
        raw = base64.b64decode(image_b64)
        return cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    except Exception as e:
        logger.warning(f"[API] Image decode failed: {type(e).__name__}: {e}")
        return None


async def julia_request(payload: dict, timeout_ms: int = 150) -> dict:
    """S1: one call path to the Julia physics tier (ZMQ REQ :5555).

    Every physics call previously inlined its own socket setup/teardown, which is how BUG-25
    (leaked sockets on the error path) happened twice in the same file. This owns the LINGER
    setting and the `finally: close()`, so a new physics call site cannot reintroduce it.

    Returns `{"status": "unavailable"|"timeout", ...}` rather than raising — the vision pipeline
    must degrade when Julia is down, never stall behind it. The timeout defaults to the same
    150 ms budget the lethality dispatch uses, which is what keeps a dead Julia off the hot path.

    LATENCY-07: a circuit breaker sits in front of the socket. "Degrades when Julia is down" was only
    half true — a *dead* Julia still charged the caller the FULL timeout on every call, because a
    timeout is indistinguishable from slowness until you have waited out the budget. With the
    enrichment pass issuing up to four calls at ENRICHMENT_TIMEOUT_MS each plus the critical TTC
    dispatch at CRITICAL_PHYSICS_TIMEOUT_MS, a Julia that has stopped answering costs up to 165 ms
    per frame to learn nothing, on every frame, indefinitely. That is not a hypothetical: CLAUDE.md
    BOOT-02 records that Julia never started at all on any boot until the launcher was fixed, and
    `logs/julia.log` was 44 bytes of "The system cannot find the path specified."

    After `_JULIA_BREAKER_THRESHOLD` consecutive failures the breaker opens and calls return
    `unavailable` immediately for `_JULIA_BREAKER_COOLDOWN_S`, then one probe is allowed through.
    A single success closes it. The degraded behaviour is identical either way — callers already
    handle `status: unavailable` — the difference is that it now costs microseconds to find out.
    """
    global _julia_consecutive_failures, _julia_breaker_opened_at

    if _julia_consecutive_failures >= _JULIA_BREAKER_THRESHOLD:
        if time.time() - _julia_breaker_opened_at < _JULIA_BREAKER_COOLDOWN_S:
            return {"status": "unavailable", "type": payload.get("type", ""),
                    "detail": "circuit breaker open"}
        # Cooldown elapsed: let exactly one probe through by resetting the counter to just below
        # the threshold. If it fails, the next call re-opens the breaker for another cooldown.
        _julia_consecutive_failures = _JULIA_BREAKER_THRESHOLD - 1
        logger.info("[Julia] Circuit breaker cooldown elapsed; probing.")

    socket = None
    try:
        socket = zmq_ctx.socket(zmq.REQ)
        socket.setsockopt(zmq.LINGER, 0)
        socket.connect("tcp://127.0.0.1:5555")
        await socket.send_json(payload)
        if await socket.poll(timeout_ms):
            reply = await socket.recv_json()
            _julia_consecutive_failures = 0      # one good answer closes the breaker
            return reply
        _julia_consecutive_failures += 1
        if _julia_consecutive_failures == _JULIA_BREAKER_THRESHOLD:
            _julia_breaker_opened_at = time.time()
            logger.warning(f"[Julia] {_JULIA_BREAKER_THRESHOLD} consecutive failures — opening "
                           f"circuit breaker for {_JULIA_BREAKER_COOLDOWN_S}s. Physics calls "
                           f"return 'unavailable' immediately instead of paying the timeout.")
        return {"status": "timeout", "type": payload.get("type", "")}
    except Exception as e:
        _julia_consecutive_failures += 1
        if _julia_consecutive_failures == _JULIA_BREAKER_THRESHOLD:
            _julia_breaker_opened_at = time.time()
            logger.warning(f"[Julia] {_JULIA_BREAKER_THRESHOLD} consecutive failures — opening "
                           f"circuit breaker for {_JULIA_BREAKER_COOLDOWN_S}s.")
        logger.warning(f"[Julia] {payload.get('type', 'physics')} request failed: "
                       f"{type(e).__name__}: {e}")
        return {"status": "unavailable", "type": payload.get("type", ""), "detail": str(e)}
    finally:
        if socket is not None:
            socket.close()


class PhysicsRequest(BaseModel):
    type: str
    params: dict = {}


@app.post("/api/physics", dependencies=[Depends(verify_api_key)])
async def physics(payload: PhysicsRequest):
    """S1: direct access to the Julia physics tier.

    Exposes the nine functions that were implemented in `kalman_physics.jl` but had no dispatch
    branch — blueprint features 44, 47, 49, 50, 51, 52, 53, 54, 56, 57. Accepted `type` values
    mirror `bridge.jl`: trailer_swing, slipperiness, hidden_threats, safest_grid,
    bounce_trajectory, erratism_score, gap_exploitation, limb_extension, bbox_flexibility,
    linear_trajectory, crowd_nav.
    """
    result = await julia_request({"type": payload.type, **payload.params}, timeout_ms=1000)
    if result.get("status") in ("unavailable", "timeout"):
        raise HTTPException(
            status_code=503,
            detail=f"Julia physics tier is {result['status']}. Start it with: julia bridge.jl",
        )
    return result


class GoalRequest(BaseModel):
    goal: str


@app.post("/api/plan_goal", dependencies=[Depends(verify_api_key)])
async def plan_goal(payload: GoalRequest):
    """Feature 96: decompose a spoken multi-step goal and start executing it."""
    steps = manager.planner.plan(payload.goal)
    if not steps:
        return {"steps": [], "spoken": "I could not turn that into steps I can follow."}
    first = steps[0]
    spoken = f"Plan set: {len(steps)} step{'s' if len(steps) != 1 else ''}. Starting with {first['action']} {first['target']}."
    manager.tts_mixer.play_spatial_audio(spoken, urgency=2)
    return {"steps": steps, "spoken": spoken}


@app.get("/api/plan_status", dependencies=[Depends(verify_api_key)])
async def plan_status():
    """Feature 96: what is the assistant currently trying to do?"""
    return {"steps": manager.planner.steps, "current": manager.planner.current_step(),
            "suspended": manager.planner.suspended}


class WaypointRequest(BaseModel):
    label: str
    x: float = 0.0
    y: float = 0.0
    heading_deg: float = 0.0


@app.post("/api/waypoint", dependencies=[Depends(verify_api_key)])
async def drop_waypoint(payload: WaypointRequest):
    """Feature 116: leave an audio-tactile breadcrumb at the current position."""
    waypoint = manager.routing_engine.drop_waypoint(
        payload.label, (payload.x, payload.y), payload.heading_deg
    )
    manager.tts_mixer.play_spatial_audio(f"Waypoint dropped: {payload.label}.", urgency=1)
    return {"waypoint": waypoint}


@app.get("/api/waypoint/bearing", dependencies=[Depends(verify_api_key)])
async def waypoint_bearing(x: float = 0.0, y: float = 0.0, label: str = ""):
    """Feature 116: bearing and distance back to a breadcrumb, with its drift estimate."""
    result = manager.routing_engine.bearing_to_waypoint((x, y), label)
    manager.tts_mixer.play_spatial_audio(result["instruction"], urgency=2)
    return result


class TraversalRecord(BaseModel):
    origin: str
    destination: str


@app.post("/api/record_traversal", dependencies=[Depends(verify_api_key)])
async def record_traversal(payload: TraversalRecord):
    """Feature 113 (S6): mark a journey as completed, which is what earns route familiarity.

    Called when the user actually arrives, not on every frame — standing still in a doorway must
    not train the system to go quiet.
    """
    count = manager.independence_mode.record_traversal(payload.origin, payload.destination)
    return {
        "traversals": count,
        "suppressing": manager.independence_mode.should_suppress_guidance(
            payload.origin, payload.destination),
        "status": manager.independence_mode.status(payload.origin, payload.destination),
    }


class PoetRequest(BaseModel):
    image_b64: str = ""
    scene_tags: list = []


@app.post("/api/describe_scene", dependencies=[Depends(verify_api_key)])
async def describe_scene(payload: PoetRequest, mode: str = "poet"):
    """Feature 124 (S9): Generative Aesthetic Description — Poet Mode.

    Prefers the VLM when a frame and weights are both available, because a description built from
    actual pixels beats one built from a tag list. Falls back to the tag-based LLM path, then to
    a deterministic sentence. Every layer is real output; none of them claims to have seen
    something it did not.
    """
    loop = asyncio.get_running_loop()

    frame = _decode_b64_frame(payload.image_b64)
    if frame is not None and getattr(manager.cognitive_vision, "vlm_loaded", False):
        description = await loop.run_in_executor(
            None, manager.cognitive_vision.describe_scene_poetically, frame)
        source = "vlm"
    else:
        description = await loop.run_in_executor(
            None, manager.routing_engine.generative_aesthetic_description,
            payload.scene_tags or ["open space"])
        source = "llm" if manager.routing_engine.llm else "template"

    manager.tts_mixer.play_spatial_audio(description, urgency=1)
    return {"mode": mode, "description": description, "source": source}


class ManualQuery(BaseModel):
    question: str


@app.post("/api/manual", dependencies=[Depends(verify_api_key)])
async def voice_manual(payload: ManualQuery):
    """Feature 86: the system answers questions about itself from its own documentation."""
    loop = asyncio.get_running_loop()
    answer = await loop.run_in_executor(
        None, manager.rag_orchestrator.interactive_voice_manual, payload.question
    )
    manager.tts_mixer.play_spatial_audio(answer, urgency=1)
    return {"answer": answer}


class CrossLingualQuery(BaseModel):
    query: str
    source_lang: str = "auto"


@app.post("/api/cross_lingual_query", dependencies=[Depends(verify_api_key)])
async def cross_lingual_query(payload: CrossLingualQuery):
    """Feature 88: query in any supported language against the English memory store."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None, manager.rag_orchestrator.cross_lingual_query, payload.query, payload.source_lang
    )


class MoodQuery(BaseModel):
    mood: str
    n_results: int = 3


@app.post("/api/mood_recall", dependencies=[Depends(verify_api_key)])
async def mood_recall(payload: MoodQuery):
    """Feature 91: retrieve memories aligned with the user's current emotional state."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None, manager.rag_orchestrator.emotionally_aligned_recall, payload.mood, payload.n_results
    )


@app.get("/api/temporal_changes", dependencies=[Depends(verify_api_key)])
async def temporal_changes(window_days: float = 14.0):
    """Feature 89: what has changed in the environment inside the window."""
    return {"window_days": window_days,
            "changes": manager.rag_orchestrator.temporal_summary(window_days)}


class TemporalObservation(BaseModel):
    entity: str
    location: str
    state: str = "present"


@app.post("/api/temporal_observation", dependencies=[Depends(verify_api_key)])
async def temporal_observation(payload: TemporalObservation):
    """Feature 89: record an (entity, place, state) edge into the temporal knowledge graph."""
    manager.rag_orchestrator.record_temporal_observation(
        payload.entity, payload.location, payload.state
    )
    return {"status": "recorded",
            "history": manager.rag_orchestrator.describe_change(payload.entity, payload.location)}


@app.get("/api/drift_heatmap", dependencies=[Depends(verify_api_key)])
async def drift_heatmap():
    """Feature 109: where the model performs worst, worst cell first."""
    return {"cells": manager.drift_monitor.heatmap()}


class RouteCritiqueRequest(BaseModel):
    destination: str
    current_location: str = "front_door"
    objective: str = "SAFEST"
    weather: str = "clear"


@app.post("/api/route_critique", dependencies=[Depends(verify_api_key)])
async def route_critique(payload: RouteCritiqueRequest):
    """Feature 97: the Devil's Advocate attacks the proposed route before the user walks it."""
    path = manager.routing_engine.full_path(
        payload.current_location, payload.destination, payload.objective
    )
    if not path:
        return {"path": [], "objections": ["I cannot find a route to critique."],
                "recommendation": "reconsider"}
    critique = manager.devils_advocate.critique(
        path, graph=manager.routing_engine.graph, weather=payload.weather
    )
    critique["path"] = path
    # Feature 121: the same route, expressed in touchable landmarks.
    critique["landmark_route"] = manager.routing_engine.semantic_landmark_route(path)
    return critique


class MicroBranchRequest(BaseModel):
    current_node: str
    destination: str
    blocked_from: str
    blocked_to: str
    objective: str = "SAFEST"


@app.post("/api/micro_branch", dependencies=[Depends(verify_api_key)])
async def micro_branch(payload: MicroBranchRequest):
    """Feature 120: the path is blocked — offer real alternatives rather than just stopping."""
    result = manager.routing_engine.micro_branch(
        payload.current_node, payload.destination,
        (payload.blocked_from, payload.blocked_to), payload.objective
    )
    manager.tts_mixer.play_spatial_audio(result["spoken"], urgency=4)
    return result


class PlatoonRequest(BaseModel):
    x: float = 0.0
    y: float = 0.0
    speed_mps: float = 1.2
    peers: list = []


@app.post("/api/platoon_step", dependencies=[Depends(verify_api_key)])
async def platoon_step(payload: PlatoonRequest):
    """Feature 123: keep a walking group in formation, and catch anyone falling behind."""
    result = manager.routing_engine.platoon_step(
        (payload.x, payload.y), payload.peers, payload.speed_mps
    )
    if result.get("stragglers"):
        manager.tts_mixer.play_spatial_audio(result["spoken"], urgency=4)
    return result


class CalendarRequest(BaseModel):
    events: list = []


@app.post("/api/workspace_schedule", dependencies=[Depends(verify_api_key)])
async def workspace_schedule(payload: CalendarRequest):
    """Feature 128: turn the calendar into a leave-now instruction."""
    result = manager.routing_engine.workspace_orchestration(payload.events)
    if result.get("leave_now"):
        manager.tts_mixer.play_spatial_audio(result["spoken"], urgency=3)
    return result


class SolarHeadingRequest(BaseModel):
    image_b64: str = ""
    latitude: float
    longitude: float


@app.post("/api/solar_heading", dependencies=[Depends(verify_api_key)])
async def solar_heading(payload: SolarHeadingRequest):
    """Feature 34: recover true north from the sun and a shadow, with no compass or network."""
    frame = _decode_b64_frame(payload.image_b64)
    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(
        None, perception.solar_shadow_heading, frame, payload.latitude, payload.longitude, None
    )
    if result["usable"]:
        manager.tts_mixer.play_spatial_audio(result["note"], urgency=2)
    return result


class FrameAnalysisRequest(BaseModel):
    image_b64: str
    mode: str                       # ocr | transit | shelf | pills | stairs | hand | glare | weather
    target: str = ""                # shelf: product name; hand: unused
    expected_count: int | None = None
    known_routes: list = []
    target_bbox: list = []          # hand: [x, y, w, h]


@app.post("/api/analyze_frame", dependencies=[Depends(verify_api_key)])
async def analyze_frame(payload: FrameAnalysisRequest):
    """On-demand single-frame perception.

    Features 31 (stairs), 35 (hand guidance), 37 (OCR), 41 (glare), 39 (weather),
    126 (transit), 133 (shelf), 134 (pill count). One route because they share the same
    request shape and the same "decode, run off the event loop, speak the result" plumbing;
    keeping them separate would have duplicated that four times.
    """
    frame = _decode_b64_frame(payload.image_b64)
    if frame is None:
        raise HTTPException(status_code=400, detail="image_b64 did not decode to an image")

    loop = asyncio.get_running_loop()
    mode = payload.mode.strip().lower()

    if mode == "ocr":
        result = await loop.run_in_executor(None, perception.ocr_in_the_wild, frame)
        spoken = result.get("text") or result.get("note", "")
    elif mode == "transit":
        result = await loop.run_in_executor(
            None, perception.read_bus_number, frame, payload.known_routes)
        spoken = result["announcement"]
    elif mode == "shelf":
        if not payload.target:
            raise HTTPException(status_code=400, detail="shelf mode requires 'target'")
        result = await loop.run_in_executor(None, perception.shelf_scan, frame, payload.target)
        spoken = result["instruction"]
    elif mode == "pills":
        result = await loop.run_in_executor(
            None, perception.count_pills, frame, payload.expected_count)
        spoken = result["message"]
    elif mode == "stairs":
        result = await loop.run_in_executor(None, perception.staircase_metronome, frame)
        spoken = result["instruction"]
    elif mode == "hand":
        if len(payload.target_bbox) != 4:
            raise HTTPException(status_code=400, detail="hand mode requires target_bbox [x,y,w,h]")
        result = await loop.run_in_executor(
            None, perception.micro_navigation, frame, tuple(payload.target_bbox))
        spoken = result["instruction"]
    elif mode == "glare":
        _, result = await loop.run_in_executor(None, perception.reduce_glare, frame)
        spoken = ("Glare reduced." if result["usable"]
                  else "The sun is in the lens; I cannot see reliably right now.")
    elif mode == "weather":
        _, result = await loop.run_in_executor(None, perception.remove_weather_artifacts, frame)
        spoken = ("Rain or snow artefacts filtered." if result["applied"]
                  else "No weather artefacts in view.")
    else:
        raise HTTPException(status_code=400, detail=f"Unknown mode '{payload.mode}'")

    # Pill counting is the one mode where a wrong answer is a medical harm, so it is spoken at
    # the urgency that guarantees delivery even under cognitive load.
    urgency = 5 if (mode == "pills" and result.get("matches_expected") is False) else 2
    if spoken:
        manager.tts_mixer.play_spatial_audio(spoken, urgency=urgency)

    return {"mode": mode, "result": result, "spoken": spoken}

# ---------------------------------------------------------------------------
# FACE RECOGNITION — Caregiver REST endpoints
# These proxy to the face_recognition_service (:8001) over HTTP.
# Require the same Bearer DASHBOARD_API_KEY as all other /api/* routes.
# ---------------------------------------------------------------------------

class FaceEnrollRequest(BaseModel):
    frame_b64: str      # base64 JPEG from camera
    name: str
    intro_text: str = ""


async def _face_svc_post(path: str, payload: dict) -> dict:
    """POST to the face recognition sidecar and return its JSON."""
    try:
        import httpx
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.post(
                f"{_FACE_REC_URL}{path}",
                json=payload,
                headers={"Authorization": f"Bearer {ipc_secret}"},
            )
            return resp.json()
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Face recognition service unavailable: {exc}"
        )


@app.post("/api/face/enroll", dependencies=[Depends(verify_api_key)])
async def face_enroll(payload: FaceEnrollRequest):
    """Passively enroll the largest face in the supplied frame.

    The person is created with approved=False (caregiver must call
    /api/face/approve/{pid} before the system will announce their name).
    This closes the elder-impersonation vector documented in INTEGRATION.md §4.
    """
    if not _FACE_REC_ENABLED:
        raise HTTPException(status_code=503, detail="Face recognition service is disabled (FACE_REC_ENABLED not set).")
    result = await _face_svc_post("/enroll", {
        "frame_b64": payload.frame_b64,
        "name": payload.name,
        "intro_text": payload.intro_text,
    })
    return result


@app.post("/api/face/approve/{pid}", dependencies=[Depends(verify_api_key)])
async def face_approve(pid: str):
    """Caregiver-only: approve a provisionally-enrolled person.

    After approval the system may announce the person's name.
    Before approval it will only say 'you have met this person before'.
    """
    if not _FACE_REC_ENABLED:
        raise HTTPException(status_code=503, detail="Face recognition service is disabled.")
    try:
        import httpx
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.post(
                f"{_FACE_REC_URL}/approve/{pid}",
                headers={"Authorization": f"Bearer {ipc_secret}"},
            )
            return resp.json()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Face recognition service unavailable: {exc}")


@app.get("/api/face/gallery", dependencies=[Depends(verify_api_key)])
async def face_gallery():
    """List all persons currently in the face recognition gallery."""
    if not _FACE_REC_ENABLED:
        return {"persons": [], "note": "Face recognition service disabled."}
    try:
        import httpx
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(
                f"{_FACE_REC_URL}/gallery",
                headers={"Authorization": f"Bearer {ipc_secret}"},
            )
            return resp.json()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Face recognition service unavailable: {exc}")


async def memory_cleanup_loop():
    while True:
        await asyncio.sleep(86400) # Every 24 hours
        try:
            manager.rag_orchestrator.forgetting_curve_cleanup()
            print("[RAG] Background memory cleanup complete.")
        except Exception as e:
            print(f"[RAG] Cleanup error: {e}")

async def vision_capture_loop():
    """Pull frames from the selected `VisionSource` and drive them through the pipeline.

    BUG-53. This loop did not exist. `VisionSourceManager.from_env()` registered the three sources
    and set `active`, but nothing ever called `select()`, `start()` or `read()` — so the phone
    bridge's sockets were never opened, `poll_streams()` always returned 0 against a `None` socket,
    and `VISION_SOURCE=phone_bridge` changed one telemetry label and nothing else. Every frame that
    has ever reached this pipeline arrived over `/ws/stream` from a client's own camera. The seam
    was real, the decoders were real, and there was no path between them.

    Only runs for sources that need pulling — see `VisionSourceManager.capture_loop_wanted()`. When
    it does not run, behaviour is exactly what it was before: `/ws/stream` drives everything.

    The frame's DEVICE timestamp is passed through to `process_video_frame`, which is the whole
    reason the seam exists; the WebSocket path has no device clock and passes None.
    """
    import time

    requested = manager.vision_sources.active
    if not VisionSourceManager.capture_loop_wanted(requested):
        logger.info(f"Vision capture loop not started for source '{requested}' — frames are "
                    f"expected to arrive over /ws/stream. Set VISION_CAPTURE_LOOP=1 to override.")
        return

    try:
        # BUG-69: this used `await asyncio.to_thread(...)` to keep a blocking camera open off the
        # event loop. For the phone bridge that is actively wrong: `start()` creates the ZMQ SUB
        # sockets, ZMQ sockets have THREAD AFFINITY, and a socket created on a worker thread and
        # then polled from the event-loop thread does not raise — it simply never delivers. The
        # symptom was a capture loop that logged "running", received the session header (that
        # arrives on the same socket, read once during connect), and then produced zero frames
        # forever, with no error and not even the idle warning below, because `read()` returned
        # None on a socket that was working perfectly for whichever thread owned it.
        #
        # Connecting a SUB socket does not block, so there is nothing to offload here. The webcam
        # is the only source whose `start()` is genuinely slow, and that path is opt-in.
        source = manager.vision_sources.select(requested)
    except Exception as e:
        logger.error(f"Vision source '{requested}' would not start: {type(e).__name__}: {e}. "
                     f"No frames will be pulled; /ws/stream still works.")
        return

    logger.info(f"Vision capture loop running on '{requested}'.")
    idle_since = time.time()

    while True:
        try:
            # Trajectory streams first: head pose and device state must describe the frame we are
            # about to process, not the one before it.
            manager.poll_phone_streams()

            frame = source.read()
            if frame is None:
                # 2 ms, not 33 ms: a source that has a frame ready must not wait a frame period to
                # be noticed, because that delay is added to an age that is already ~100 ms.
                await asyncio.sleep(0.002)
                if source.is_available and time.time() - idle_since > 5.0:
                    idle_since = time.time()
                    logger.warning(f"Vision source '{requested}' has produced no frame for 5 s "
                                   f"(stalled={getattr(source, 'is_stalled', 'n/a')}).")
                continue
            idle_since = time.time()

            # ADMIN-05: publish the fused device orientation for the operator's spatial view.
            # Set HERE, where the Frame object is already in hand, rather than threading another
            # parameter through process_video_frame's signature — the hot path gains one attribute
            # assignment and no new argument. `rotation_quaternion` is None on a source that does
            # not supply one, and `_device_heading_deg` returns None rather than inventing north.
            manager.last_frame_rotation_q = frame.rotation_quaternion
            result, blurred_bytes, telemetry_dict = await manager.process_video_frame(
                frame.jpeg, capture_ns=frame.capture_ns)

            await manager.broadcast_frame(blurred_bytes)   # VIDEO-06
            if telemetry_dict:
                await manager.broadcast_telemetry(json.dumps(telemetry_dict))

        except asyncio.CancelledError:
            break
        except Exception as e:
            # Same contract as the WebSocket handler: a frame fault degrades, it never takes the
            # capture loop down and leaves the user walking with a silent assistant.
            logger.error(f"Vision capture loop fault: {type(e).__name__}: {e}")
            await asyncio.sleep(0.1)

    source.stop()          # same thread that created the sockets (BUG-69)
    logger.info(f"Vision capture loop for '{requested}' stopped.")


async def system_log_tail_loop():
    """Polls logs/rust.log, logs/julia.log, and logs/phone_bridge.log for new content (written by
    Boot-System.bat's output redirection — see its comments) and broadcasts every new line, from
    every source including this process's own stdout/stderr Tee, to the dashboard's telemetry
    websocket. A plain polling loop rather than filesystem-event notifications on purpose: this
    runs identically on whatever OS Boot-System.bat's redirected files land on, needs no extra
    dependency, and half a second of latency on a log line is irrelevant next to what it's next
    to in this codebase (a 33ms frame budget) — this is for a human watching a screen, not a
    safety decision.
    """
    while True:
        await system_log_hub.tail_files_once()
        await system_log_hub.broadcast_new_entries(manager)
        await asyncio.sleep(0.5)


async def _startup_greeting() -> None:
    """UX-08: introduce the assistant and offer the user a choice, once, at boot.

    Why this is a real requirement and not decoration: this system otherwise begins by narrating
    hazards at a person who has had no signal that it is running, does not know what it is, and
    has not been offered any control over it. For a user who cannot see a screen, the spoken
    channel is the ONLY place the system can announce its own existence.

    Deliberately delayed rather than spoken from the startup event directly. Three things must be
    true before this can land in the user's ear rather than into a void: the TTS worker thread has
    to exist, the phone-audio link probe has to have run, and the vision loop's own first
    utterances must not be racing it. `GREETING_DELAY_S` covers all three without needing a
    handshake with any of them.

    Urgency 2 on purpose. Anything at SPEECH_PREEMPT_URGENCY or above would clear the queue
    (HAZARD-02), and a greeting that discards a real hazard warning to introduce itself would be
    precisely the wrong trade. If a hazard fires during boot, the hazard wins and the greeting is
    dropped as stale — which is correct.
    """
    if not GREETING_ENABLED:
        return
    try:
        await asyncio.sleep(GREETING_DELAY_S)
        # PART 4: introduce, then WAIT. `intro_spoken()` moves to STARTUP_LISTENING, which holds
        # the floor — so the user's "start navigation" is dispatched by mic_listener without
        # needing a wake phrase first. Navigation does not begin until they ask for it.
        _assistant.begin()
        manager.tts_mixer.play_spatial_audio(
            assistant_state.INTRO_TEXT, urgency=2, lang=manager.preferred_language,
            kind=speech_arbiter.INTERACTION)
        _assistant.intro_spoken()
        print(f"[GREETING] {assistant_state.INTRO_TEXT}")
        logger.info(f"[VOICE_SM] INTRO -> STATE={_assistant.state} "
                    f"holds_floor={_assistant.holds_floor} "
                    f"navigation_running={_assistant.navigation_running}")
    except Exception as e:
        # A greeting must never be able to take down the boot it is greeting.
        logger.warning(f"[GREETING] Skipped: {type(e).__name__}: {e}")


@app.on_event("startup")
async def startup_event():
    print("========================================")
    print(" BLIND ASSISTANT SYSTEM STARTUP         ")
    print("========================================")
    llm_key = os.environ.get("GOOGLE_API_KEY")
    print(f" LLM Configured: {'Yes (Gemini)' if llm_key else 'No (Degraded CoT mode)'}")
    print(f" Twilio SOS: {'Configured' if twilio_configured else 'Missing Credentials (Mock Mode)'}")
    # UX-04: name the backend that actually loaded. This line hard-coded "YOLO11s/C++" and so
    # reported the C++ core while the CUDA detector was doing the work — the banner is the first
    # thing anyone reads at boot, and it was confidently wrong about the single most important
    # thing on it. `vision_backend_name` is set by the selection chain in __init__.
    _backend = getattr(manager, "vision_backend_name", "unknown")
    _online = getattr(manager, "vision_engine_online", False)
    _labels = {"cpp-cpu": "Online (C++ core, CPU)",
               "gpu-cuda": "Online (GPU detector, CUDA)",
               "gpu-cpu": "Online (GPU detector, CPU fallback)",
               "mock-blind": "OFFLINE — detections will be empty"}
    print(f" Vision Engine: {_labels.get(_backend, 'Offline (Mock)') if _online else 'Offline (Mock)'}")
    print(f" VLM State: {'Loaded (LLaVA v1.5)' if getattr(manager.cognitive_vision, 'vlm_loaded', False) else 'Offline'}")
    # "Hardware Accel: Active" was true only for the CUDA path; the CPU backends were reporting
    # acceleration they do not have.
    print(f" Hardware Accel: {'Active (CUDA)' if _backend == 'gpu-cuda' else 'None (CPU)'}")
    print("========================================")
    
    asyncio.create_task(zmq_hub_loop())
    asyncio.create_task(rust_heartbeat_loop())
    # BUG-53: without this the VisionSource seam is inert and the phone bridge cannot deliver a
    # single frame. Returns immediately for sources that /ws/stream drives.
    asyncio.create_task(vision_capture_loop())
    asyncio.create_task(udp_telemetry_loop())
    asyncio.create_task(audio_ingestion_loop())
    asyncio.create_task(memory_cleanup_loop())
    asyncio.create_task(system_log_tail_loop())
    # UX-08: greet the user and hand them the controls.
    asyncio.create_task(_startup_greeting())

def _send_audio_alert_to_cpp(command: str):
    """GAP-4 fix: Routes audio DSP emergency alerts to C++ VoiceGuidance via UDP :5557.
    Uses the same command channel as privacy mode (PRIVACY_ON / PRIVACY_OFF).
    C++ BlindAssistant_VC.cpp dispatches string commands in its UDP recv thread."""
    try:
        secret = os.environ["IPC_SECRET"]
        sock = std_socket.socket(std_socket.AF_INET, std_socket.SOCK_DGRAM)
        sock.sendto(f"AUTH {secret}|{command}".encode('utf-8'), ("127.0.0.1", 5557))
        sock.close()
    except Exception as e:
        logger.error(f"Failed to send audio alert to C++: {e}")

_audio_emit_state: dict = {}


def _audio_should_emit(key: str, interval_s: float, value=None) -> bool:
    """Rate-limit a per-iteration audio event to at most one per `interval_s`.

    BUG-70. `audio_ingestion_loop` runs at ~43 Hz (1024 samples at 44.1 kHz) and every iteration
    both printed its findings and broadcast a spectrogram to every dashboard client. Measured on a
    live run: **864 `audio_spectrogram` messages in 20 seconds** on the same WebSocket the video
    feed uses, and ~24,000 stdout lines in ten minutes, mostly the same two sentences repeated.

    Two separate costs. The telemetry socket is shared with `video_frame`, so the spectrogram was
    competing with the live camera for the same connection. And a log where one unchanging message
    repeats 43 times a second is a log nobody reads — which is how the Rust heartbeat failing 220
    times in a row went unnoticed in this very session.

    Repetition is what gets dropped, never new information: a changed `value` emits immediately
    regardless of the interval, so a genuine transition is never delayed.
    """
    import time as _t
    now = _t.monotonic()
    last_t, last_v = _audio_emit_state.get(key, (0.0, object()))
    if value is not None and value != last_v:
        _audio_emit_state[key] = (now, value)
        return True
    if now - last_t >= interval_s:
        _audio_emit_state[key] = (now, value if value is not None else last_v)
        return True
    return False


async def audio_ingestion_loop():
    if not HAS_PYAUDIO:
        print("[Audio DSP] Skipping live microphone ingestion — pyaudio/portaudio not installed.")
        return
    print("[Audio DSP] Starting live microphone ingestion...")
    try:
        CHUNK = 1024
        FORMAT = pyaudio.paFloat32
        CHANNELS = 1
        RATE = 44100
        
        # Phase 2: Wire environment calibration (Feature 50)
        manager.audio_processor.calibrate_environment(np.zeros(CHUNK, dtype=np.float32), RATE)
        
        p = pyaudio.PyAudio()
        stream = p.open(format=FORMAT, channels=CHANNELS, rate=RATE, input=True, frames_per_buffer=CHUNK)
        while True:
            try:
                loop = asyncio.get_running_loop()
                data = await loop.run_in_executor(None, stream.read, CHUNK, False)
                audio_data = np.frombuffer(data, dtype=np.float32)
                
                # Phase 5: EEG focus throttling
                if manager.eeg:
                    eeg_state = manager.eeg.read_cognitive_state()
                    if eeg_state and eeg_state["stress_warning"]:
                        # Mute lower priority environmental warnings if user is highly focused/stressed
                        manager.audio_processor.is_calibrated = False # Mocking a way to pause DSP
                    else:
                        manager.audio_processor.is_calibrated = True
                
                # Feature 77: Voice Activity Detection (VAD) / Anti-barging.
                # This used to be a bare `rms > 0.05`, which cannot tell the user's voice from a
                # passing bus — so the assistant muted itself in traffic, which is precisely
                # where it must keep talking. `voice_activity_detection` additionally requires
                # the energy to sit in the voice band with a speech-like zero-crossing rate.
                manager.user_is_speaking = manager.audio_processor.voice_activity_detection(
                    audio_data, RATE
                )

                # Feature 68: Wind Noise Cancellation. Announce the degradation rather than
                # silently guessing from a buffeted signal (Degradation Principle 1).
                stereo_pair = np.column_stack((audio_data, audio_data))
                wind = manager.audio_processor.wind_level(stereo_pair, RATE)
                if wind > 0.8:
                    audio_data = manager.audio_processor.wind_noise_cancellation(stereo_pair, RATE)
                    if manager._frame_index % 300 == 0:
                        print(f"[Audio DSP] Heavy wind ({wind:.2f}) — acoustic warnings degraded.")

                # Feature 63: Vocal Panic Detection
                if manager.audio_processor.user_bio_vocal_panic_detection(audio_data, RATE):
                    await manager.broadcast_telemetry(json.dumps({"type": "governance_alert", "action": "SOS_DISPATCH"}))
                    # GAP-4 fix: Also trigger C++ voice alert so the blind user hears it immediately
                    await loop.run_in_executor(None, _send_audio_alert_to_cpp, "SOS_ALERT")
                    print("[Audio DSP] Panic detected — SOS alert sent to C++ voice engine.")
                    
                # Feature 66: Medical Distress Audio Detection
                if manager.audio_processor.medical_distress_audio_detection(audio_data, RATE):
                    await manager.broadcast_telemetry(json.dumps({"type": "governance_alert", "action": "SOS_DISPATCH"}))
                    # GAP-4 fix: Also trigger C++ voice alert
                    await loop.run_in_executor(None, _send_audio_alert_to_cpp, "EMERGENCY_DETECTED")
                    print("[Audio DSP] Medical distress detected — emergency alert sent to C++ voice engine.")
                    
                # Feature 58: Doppler Shift. BUG-72 fixed the false-positive-on-noise bug (was
                # reporting ~335 m/s, i.e. speed of sound, on a quiet desk). Deep-scan fix went
                # further: doppler_shift_velocity_modeling now keeps a short rolling buffer
                # internally (see its docstring in audio.py) so it can actually resolve a real,
                # moderate approach speed instead of only ever reading 0 or near-max-speed — this
                # call site itself didn't need to change, just the function it calls.
                vel = manager.audio_processor.doppler_shift_velocity_modeling(audio_data, RATE, 400.0)
                if vel > 5.0 and _audio_should_emit("doppler", 5.0, round(vel / 25.0)):
                    print(f"[Audio DSP] High speed object detected via Doppler: {vel:.1f} m/s")
                    
                # Feature 60: Acoustic SLAM. BUG-72 — this called acoustic_slam_mapping() on two
                # consecutive slices of the SAME passively-recorded buffer as if one were a real
                # emitted reference pulse. There is no pulse-emission subsystem anywhere in this
                # repo to feed it a genuine emitted/echo pair, so it was really just measuring the
                # buffer's own short-term autocorrelation and reporting the result as a wall
                # distance — how a quiet desk produced "Wall/Obstacle very close at 0.01m" with
                # nothing nearby. acoustic_slam_mapping() itself is fixed (direct-path exclusion +
                # correlation-prominence gating) and unit-tested for when a real pulse source is
                # wired in; per the Honesty pattern (DEMO_MODE, GAP-7), this call site stays off
                # rather than fabricate distances from noise until that exists.
                        
                # Phase 2: Wire remaining Audio DSP orphaned functions
                whisper_alert = manager.audio_processor.whisper_detection(audio_data, RATE)
                if "WARNING" in whisper_alert:
                    print(f"[Audio DSP] {whisper_alert}")
                    await loop.run_in_executor(None, _send_audio_alert_to_cpp, "WHISPER_DETECTED")
                    
                filtered_audio = manager.audio_processor.acoustic_honk_filtering(audio_data, RATE)
                
                stereo_audio = np.column_stack((audio_data, audio_data))
                if manager.audio_processor.deceptive_proxemics_tracker(stereo_audio, RATE)                         and _audio_should_emit("proxemics", 5.0):
                    print("[Audio DSP] Proxemics Warning!")
                    await loop.run_in_executor(None, _send_audio_alert_to_cpp, "PROXIMITY_WARNING")
                    
                spec_result = manager.audio_processor.acoustic_material_spectrogram(audio_data, RATE)
                if spec_result and _audio_should_emit(
                        "spectrogram", 0.25,
                        spec_result.get("material") if isinstance(spec_result, dict) else spec_result):
                    await manager.broadcast_telemetry(json.dumps({"type": "audio_spectrogram", "material": spec_result}))
                    
                manager.audio_processor.acoustic_footprint_biometrics(audio_data, RATE, {})
                
            except Exception as loop_e:
                print(f"[Audio DSP Loop Error] {loop_e}")
                
            await asyncio.sleep(0.01)
    except ImportError:
        print("[Audio DSP] pyaudio not installed. Skipping live audio ingestion.")
    except Exception as e:
        print(f"[Audio DSP] Microphone unavailable: {e}")

class UDPProtocol(asyncio.DatagramProtocol):
    def datagram_received(self, data, addr):
        global g_privacy_mode
        try:
            msg = json.loads(data.decode('utf-8'))
            if msg.get("type") == "scene":
                # BUG-54: this datagram is the evidence that BlindAssistant.exe is running its own
                # camera loop. Without recording it the standalone source reported itself dead
                # forever, and `check_exclusive()` could not see the exact overlap — exe plus
                # phone, or exe plus /ws/stream — that AR-01 exists to catch.
                _exe_source = manager.vision_sources.sources.get("standalone_exe")
                if _exe_source is not None:
                    _exe_source.mark_active()

                labels = msg.get("labels", [])
                if labels:
                    manager.rag_orchestrator.process_scene(labels, location="Current Location")
                    
                    # Auto-trigger privacy mode for sensitive environments
                    lower_labels = [l.lower() for l in labels]
                    if any("atm" in l or "bank" in l for l in lower_labels) and not g_privacy_mode:
                        g_privacy_mode = True
                        print("[Semantic Router] Detected sensitive environment (ATM/Bank). Enabling Privacy Mode.")
                
                pedestrians = msg.get("pedestrians", [])
                if pedestrians:
                    asyncio.create_task(process_social_force(pedestrians))
            elif msg.get("type") == "local_sos":
                manager.tts_mixer.play_spatial_audio(
                    "NETWORK OFFLINE. LOCAL SOS FALLBACK ACTIVATED. PLAYING SIREN.", urgency=5)
                print("[Python Hub] Received local SOS request from Rust due to network failure.")

            # GAP-5 fix: bridges/gps_bridge.py and bridges/imu_bridge.py have always published to
            # this exact socket, but the handler only understood "scene" and "local_sos" — so every
            # GPS fix and every IMU sample was parsed and then silently dropped. Meanwhile
            # process_video_frame read position from a `gps_feed.nmea` file that nothing in the repo
            # ever writes, so live GPS could not reach routing at all. Both streams are now consumed.
            elif msg.get("type") == "gps_raw":
                nmea = msg.get("nmea", "")
                fix = manager.routing_engine.parse_rtk_gps_nmea(nmea)
                if fix:
                    manager.last_gps_fix = fix
                    manager.last_gps_nmea = nmea

            elif msg.get("type") == "imu_raw":
                accel = msg.get("accel", {})
                manager.ingest_imu_sample(accel)

        except Exception as e:
            logger.error(f"[UDP Hub] Malformed datagram from {addr}: {type(e).__name__}: {e}")

async def process_social_force(pedestrians):
    # BUG-25 fix (same class as the Julia physics dispatch): req_socket.close() was only reached on
    # the success path, leaking a socket per failed crowd-nav request.
    req_socket = None
    try:
        req_socket = zmq_ctx.socket(zmq.REQ)
        req_socket.setsockopt(zmq.LINGER, 0)
        req_socket.connect("tcp://127.0.0.1:5555")

        payload = {
            "type": "crowd_nav",
            "pedestrians": pedestrians
        }
        await req_socket.send_json(payload)
        
        if await req_socket.poll(1000):
            reply = await req_socket.recv_json()
            fx = reply.get("force_x", 0.0)
            fy = reply.get("force_y", 0.0)

            # Deep-scan fix: Julia's calculate_optimal_path already computes a steering
            # instruction from BOTH fx and fy — including "Stop. Dense crowd ahead." when
            # total_force_y < -1000.0 — and now sends it as "instruction" (previously computed
            # and silently discarded on the Julia side; see bridge.jl). This used to re-derive a
            # weaker approximation independently: only fx was ever checked, so a dense-crowd
            # "stop" warning could not be produced here no matter what fy was, and the >200/< -200
            # thresholds didn't match Julia's own >500/< -500. Prefer Julia's judgment; keep the
            # old fx-only heuristic only as a fallback for a reply that omits the field.
            instruction = reply.get("instruction")
            if instruction and instruction not in ("Path clear. Continue straight.", "Maintain course."):
                command = instruction
            else:
                command = ""
                if fx > 200: command = "Keep slightly right. Crowd moving left."
                elif fx < -200: command = "Keep slightly left. Crowd moving right."
            
            if command:
                # BUG-35 follow-on: the C++ command listener now distinguishes machine tokens
                # (SOS_ALERT, PRIVACY_ON, ...) from free prose. Prose must carry the SAY: prefix or
                # it is treated as an unrecognised token and dropped rather than spoken.
                secret = os.environ["IPC_SECRET"]
                sock = std_socket.socket(std_socket.AF_INET, std_socket.SOCK_DGRAM)
                sock.sendto(f"AUTH {secret}|SAY:{command}".encode('utf-8'), ("127.0.0.1", 5557))
                sock.close()
                print(f"[Social Force] Sent audio nudge: {command}")
    except Exception as e:
        print(f"[Social Force Error] {e}")
    finally:
        if req_socket is not None:
            req_socket.close()

async def udp_telemetry_loop():
    loop = asyncio.get_running_loop()
    # BUG-1 fix: C++ sends UDP to :5558 (dedicated UDP port).
    # ZMQ PULL stays on :5554 (ZMQ-native only, fed by mock_cpp_publisher.py in dev).
    # These are separate kernel sockets — no collision possible.
    print("[UDP Hub] Starting UDP listener on port 5558 (C++ telemetry channel)...")
    try:
        await loop.create_datagram_endpoint(
            lambda: UDPProtocol(),
            local_addr=('127.0.0.1', 5558)
        )
    except Exception as e:
        print(f"[UDP Hub Error] {e}")

async def rust_heartbeat_loop():
    """BUG-44 fix: the Rust governance heartbeat used to be sent from inside zmq_hub_loop, nested
    under `msg = await pull_socket.recv_json()` on the :5554 ZMQ PULL socket. That socket is only
    ever fed by mock_cpp_publisher.py (grep-verified: no other file in this repo publishes to
    :5554), Boot-System.bat does not start that mock, and neither real vision path — the pybind
    /ws/stream route nor the standalone exe's UDP :5558 scene telemetry — touches it either. So in
    the documented boot sequence the heartbeat body was unreachable: Rust's TelemetryState sat on
    its constructor defaults (battery 87, thermal 40, confidence 0.95) forever, and guardian_angel
    evaluated that fixed 0.95 every 5s poll, never the SOS branch. That is the exact BUG-26 failure
    mode recurring one level up from the fix already in place.

    This loop owns the :9000 connection independently, on its own clock, using data that does not
    depend on any C++ message arriving: psutil for thermal/battery (OS-level, always real), and
    manager.last_ai_confidence — kept current by _process_video_frame_inner on every real frame the
    pybind path processes, defaulting to 0.95 (matching Rust's own default) before the first frame.
    The SC-02 caregiver webhook moved here too: it had the identical structural flaw (evaluated
    only when a mock message arrived), and now runs off the same real confidence signal.
    """
    global g_privacy_mode, g_privacy_notified
    reader, writer = None, None

    async def _connect():
        """Open and authenticate a fresh :9000 link, or return (None, None).

        BUG-67: the previous version printed "Connected and authenticated" immediately after
        `drain()` — that is, after *sending* the AUTH line, without waiting to learn whether Rust
        accepted it. Rust closes the socket on a mismatch, so the log asserted a fact it had not
        checked and the operator saw a healthy line for a link that was already dead.
        """
        try:
            r, w = await asyncio.open_connection('127.0.0.1', 9000)
            w.write(f"AUTH {os.environ['IPC_SECRET']}\n".encode('utf-8'))
            await w.drain()
            print("[Rust Heartbeat] AUTH sent to Rust governance on :9000.")
            return r, w
        except Exception as e:
            print(f"[Rust Heartbeat] Could not connect to Rust Governance: {e}")
            return None, None

    reader, writer = await _connect()

    lost_frames = 0
    _exclusivity_ticks = 0
    _heartbeat_failures = 0
    while True:
        try:
            ai_confidence = manager.last_ai_confidence
            real_thermal = psutil.cpu_percent(interval=None) or 40.0
            battery_percent = _battery_percent(refresh=True)

            # SC-02: Twilio Caregiver Webhook — moved from zmq_hub_loop (see docstring above).
            if ai_confidence < 0.20:
                lost_frames += 1
                if lost_frames > 10:
                    print("[Rust Heartbeat] TRIGGERING CAREGIVER INTERVENTION WEBHOOK!")
                    account_sid = os.environ.get("TWILIO_ACCOUNT_SID", "")
                    auth_token = os.environ.get("TWILIO_AUTH_TOKEN", "")
                    if account_sid and auth_token:
                        url = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json"
                        data = urllib.parse.urlencode({
                            # BUG-18 fix: unified on the same destination number as the SOS client.
                            "To": os.environ.get("EMERGENCY_CONTACT_NUMBER")
                                  or os.environ.get("TWILIO_TO_NUMBER", ""),
                            "From": os.environ.get("TWILIO_FROM_NUMBER", ""),
                            "Body": "CAREGIVER ALERT: BlindAssistant User is disoriented (Lost for 10+ frames)."
                        }).encode("utf-8")
                        req = urllib.request.Request(url, data=data)
                        auth_str = base64.b64encode(f"{account_sid}:{auth_token}".encode("utf-8")).decode("ascii")
                        req.add_header("Authorization", f"Basic {auth_str}")
                        try:
                            urllib.request.urlopen(req, timeout=5.0)
                            print("[Rust Heartbeat] Caregiver SMS Sent via Twilio.")
                        except Exception as e:
                            print(f"[Rust Heartbeat] Failed to send Caregiver SMS: {e}")
                    lost_frames = 0
            else:
                lost_frames = 0

            # AR-01. `check_exclusive()` used to be called exactly once, inside the manager's
            # constructor — before any source had started, when it was guaranteed to return "".
            # The guard could never fire. This loop always runs, so the check lives here rather
            # than in the capture loop, which only runs for pull-based sources.
            _exclusivity_ticks += 1
            if _exclusivity_ticks % 5 == 0:                 # 2 s heartbeat -> every 10 s
                _warning = manager.vision_sources.check_exclusive()
                if _warning:
                    print(_warning)

            # ADMIN-03: the "no link to Rust" bail-out USED TO BE HERE, above the packet.
            #
            # That single line is what made the guardian app's map depend on the governance
            # daemon. With Rust down, this raised before `telemetry_packet` was even constructed,
            # so the loop went straight to its reconnect handler and no position was ever
            # broadcast — while the app held a perfectly healthy WebSocket and said "Connected".
            #
            # The packet is built from this process's own state (psutil, the phone's last fix,
            # the vision source): none of it comes from Rust, and none of it needs Rust to be
            # meaningful to a caregiver. So it is built and broadcast first, and the bail-out
            # moved below the broadcast — where it still raises, still drives the reconnect, and
            # no longer takes the map down with it.
            telemetry_packet = {
                "thermal": real_thermal,
                "ai_confidence": ai_confidence,
                "privacy_mode": g_privacy_mode,
                # LATENCY-02. These two were the literals 30 and 33.
                #
                # They are not harmless placeholders. This packet is broadcast to the dashboard as
                # a `type: "telemetry"` message on exactly the same channel as the frame path's
                # real measurements, and the dashboard's reducer takes whichever arrived last. The
                # heartbeat fires every 2 s; frames arrive at 30 fps. So the health tiles flickered
                # between a real number and a constant, and — worse — a pipeline that had degraded
                # to 4 fps at 240 ms still showed "30 fps / 33 ms" twice a second. A latency
                # display that cannot report being over budget is not a latency display.
                #
                # `last_measured_*` is written by _process_video_frame_inner on every frame. None
                # until the first frame, and omitted entirely in that case, so the dashboard shows
                # "—" instead of a number nobody measured.
                **({"fps": manager.last_measured_fps} if manager.last_measured_fps else {}),
                **({"latency": manager.last_measured_latency_ms}
                   if manager.last_measured_latency_ms else {}),
                # Deep-scan fix: feeds Rust's Feature 106 OOD Data Shift Detector with the real
                # per-frame brightness computed by SymbioticHITLAgent.frame_stats, in place of
                # the hardcoded literal main.rs used to check against on every poll.
                "ambient_light": manager.last_mean_brightness,
                # AUDIO-09. The guidance-audio link state belongs on the 2-second heartbeat, not
                # only on the frame path where it started.
                #
                # Caught by watching a live dashboard: these fields were published from
                # _process_video_frame_inner, so they arrive only while frames are arriving. That
                # makes the "is the user still being spoken to?" tile go blank at exactly the
                # moment it matters most — a stalled vision pipeline, a disconnected phone, a
                # session that has not started yet. The one state where a caregiver most needs to
                # know whether audio is reaching the user was the one state that reported nothing.
                #
                # This loop runs unconditionally every 2 s and does not depend on a single frame
                # having been processed, so it is the correct owner. `status()` is a dict read, no
                # I/O. The frame path still publishes them too — same values, more often — and the
                # dashboard's per-field merge treats an absent key as "unchanged", so the two
                # publishers compose rather than fight.
                "phone_audio": manager.tts_mixer.phone_audio_client.status(),
                "audio_output_target": manager.tts_mixer.audio_output_target,
                # Configuration, not a measurement: it is knowable before the first frame, and the
                # latency tile cannot be read as good or bad without it.
                "latency_budget_ms": LAP_BUDGET_MS,
                "latency_budget_breaches": manager.latency_budget_breaches,
            }
            # S3: only assert a battery level when one actually exists. On a mains-powered
            # dev machine psutil returns None; omitting the key lets Rust keep its own default
            # (main.rs:107 unwrap_or(87.0)) instead of us fabricating a charge level that would
            # feed energy::manage_quantization and could trigger a spurious INT8 downgrade.
            if battery_percent is not None:
                telemetry_packet["battery"] = battery_percent
                # ADMIN-02. Say WHOSE battery this is.
                #
                # `battery` is overridden below with the phone's real charge whenever the phone
                # bridge is streaming, and falls back to this psutil reading — the LAPTOP's —
                # when it is not. That fallback is right for Rust, which governs quantisation on
                # the machine actually running inference. It is wrong for a person reading the
                # guardian app, where "Battery" sits directly under "Source: phone GNSS" and is
                # naturally read as the charge left in the assisted person's phone: the number
                # that says whether their navigation aid is about to switch off. A laptop on
                # mains showing 84% while the phone is at 6% is not a rounding error, it is the
                # opposite of the truth.
                #
                # So the value keeps its meaning for Rust and gains a provenance flag for
                # everyone else. Consumers that cannot say whose battery they are showing should
                # show nothing (see admin_app's Battery row).
                telemetry_packet["battery_source"] = "laptop"

            # PHONE BRIDGE: "Consume thermal_status. It is a real governance input. A phone
            # throttling itself is a reason to change behaviour upstream, not a diagnostic to log."
            # When the phone IS the camera, its thermal and battery state govern — the laptop's
            # psutil numbers describe a machine that is not carrying the sensor. Overrides rather
            # than merges, because two disagreeing thermal figures in one packet would leave Rust
            # throttling on whichever key it happened to read last.
            _phone = manager.phone_source()
            if _phone is not None:
                _phone.poll_streams()
                # GYRO-01: sensor-lane observability, on the 2 s heartbeat — never per frame.
                # Pure counter reads; no I/O, no allocation beyond the dict itself.
                telemetry_packet["gyro"] = _phone.gyro_telemetry()

                phone_state = _phone.governance_telemetry()
                if phone_state:
                    telemetry_packet.update(phone_state)
                    # ADMIN-02: the override above replaced the laptop reading with the phone's
                    # own, so the provenance flag has to follow it. Keyed off the payload rather
                    # than assumed: governance_telemetry() returns {} until a type-5 device-state
                    # packet has actually arrived, and a phone that is streaming frames but has
                    # not yet reported its battery must not be credited with one.
                    if "battery" in phone_state:
                        telemetry_packet["battery_source"] = "phone"
                if _phone.is_stalled:
                    # A type-5 packet arrives at least every 5 s, so 200 ms of silence is a fault.
                    # Rust must not keep governing on a device state that stopped being true.
                    telemetry_packet["phone_bridge_stalled"] = True
                    print("[Rust Heartbeat] Phone bridge silent >200ms — device state is stale.")

            # MOTION-01 / blueprint Feature 111. `main.rs` has parsed a `variance` field out of
            # this packet since it was written and main.py has never sent one (main.rs:210 says so
            # in its own comment), so `energy::manage_yolo_sleep_state` has spent its entire
            # existence evaluating the five literals seeded at main.rs:425. This is the line that
            # closes that loop: the real accelerometer variance, from the real phone, on every
            # heartbeat. `motion_state` rides along for the black box — Rust does not parse it
            # today, and an unknown key is ignored by its per-field-optional reader.
            motion = manager.update_motion_state()
            # MOTION-04. `variance` is sent ONLY when the classifier actually has accelerometer
            # history. This is not a tidiness rule — sending it unconditionally reintroduced
            # MOTION-02's bug one level up, and I caught it by running the stack rather than by
            # reading it:
            #
            #   [Rust-POLL]   Motion state: unknown (accel variance 0.0000)
            #   [Rust-ENERGY] User is stationary (Variance: 0.000). Forcing C++ YOLO
            #                 pipelines into SLEEP mode.
            #
            # `classify()` reports `variance: 0.0` alongside `state: "unknown"` when it has no
            # samples — an honest "nothing measured" in its own vocabulary. But 0.0 crossing the
            # wire is indistinguishable from a real reading of a perfectly still device, so Rust
            # read "no data" as "stationary" and slept the vision models. On a user whose phone
            # IMU had simply stopped reporting, that silently disables obstacle detection while
            # they are walking — the exact direction a safety system must never fail in.
            #
            # Omitting the key leaves Rust's `has_variance` false, and its poll loop then holds
            # the energy manager awake and says so. Absent means "not reported"; it must never be
            # spelled 0.0.
            if motion["state"] != "unknown":
                telemetry_packet["variance"] = motion["variance"]
            telemetry_packet["motion_state"] = motion["state"]

            if manager.last_gps_fix:
                # Rust reads these two flat keys (main.rs:303). Left exactly as they were — the
                # governance tier's parser is the one consumer that must not be disturbed.
                telemetry_packet["latitude"] = manager.last_gps_fix.get("latitude")
                telemetry_packet["longitude"] = manager.last_gps_fix.get("longitude")

                # ADMIN-01: the whole fix, for the admin panel's map.
                #
                # Only lat/lon crossed the wire before, and a map drawn from a bare coordinate
                # pair is a map that lies: it renders a 3-5 m consumer GNSS fix as a precise dot,
                # and a fix from forty seconds ago identically to one from this second. Both
                # matter to someone deciding whether a person is where the screen says.
                # `gps_telemetry()` already drops NaN components rather than zeroing them and
                # stamps `fix_type`/`is_rtk_fixed`, so forwarding it wholesale preserves the
                # "absent means not reported" contract instead of inventing defaults here.
                #
                # Nested under its own key rather than flattened: Rust parses this same line, and
                # adding six sibling keys to a packet another tier reads is how field collisions
                # start. It uses serde_json::Value + .get(), so an unknown nested object is
                # ignored — verified before adding this.
                telemetry_packet["gps"] = dict(manager.last_gps_fix)

            # ADMIN-03: the caregiver's feed goes out BEFORE the governance write, deliberately.
            #
            # These two lines used to be the other way round, and the ordering was load-bearing in
            # the worst way: `writer.drain()` raises the moment the Rust daemon is down, dropped or
            # restarting, the exception unwinds to this loop's reconnect handler, and the broadcast
            # below it never executed. The guardian app then sat on a healthy WebSocket, receiving
            # system_log and audio_spectrogram frames, and never got another position — reporting
            # "Connected" the entire time. That is the "connected on the same Wi-Fi but no
            # location" fault, and nothing in the app or the log pointed at Rust, because from
            # every angle except this one the link was fine.
            #
            # There is no ordering requirement between the two: the app is a passive observer of a
            # packet that is already fully built. Broadcasting first means a governance outage
            # costs governance only. The write still raises, so the reconnect logic below is
            # untouched.
            await manager.broadcast_telemetry(json.dumps({
                "type": "telemetry",
                "data": telemetry_packet
            }))

            # ADMIN-03: the governance bail-out, now that the caregiver has been served. Raising
            # here drives exactly the same reconnect as before — see the note above the packet.
            if writer is None:
                raise ConnectionError("no live link to Rust governance")

            writer.write(json.dumps(telemetry_packet).encode('utf-8') + b"\n")
            await writer.drain()

            try:
                response = await asyncio.wait_for(reader.readline(), timeout=0.5)
                resp_str = response.decode('utf-8').strip()
                if "PRIVACY_LOCKDOWN" in resp_str:
                    if not g_privacy_notified:
                        print("[Rust Heartbeat] Rust confirmed Privacy Lockdown! Blurring Edge Feed.")
                        secret = os.environ["IPC_SECRET"]
                        sock = std_socket.socket(std_socket.AF_INET, std_socket.SOCK_DGRAM)
                        sock.sendto(f"AUTH {secret}|PRIVACY_ON".encode('utf-8'), ("127.0.0.1", 5557))
                        sock.close()
                        g_privacy_notified = True
                elif "SOS_DISPATCH" in resp_str:
                    manager.xai.log_reasoning("Triggered Emergency SOS", "Rust Governance detected critical failure.")
                    print("[Rust Heartbeat] Rust triggered SOS!")
                    await manager.broadcast_telemetry(json.dumps({"type": "governance_alert", "action": "SOS_DISPATCH"}))
                elif "THROTTLE" in resp_str:
                    manager.xai.log_reasoning("Throttled Engine", "Rust Governance detected thermal overload.")
                    await manager.broadcast_telemetry(json.dumps({"type": "governance_alert", "action": "THROTTLE"}))

                if not g_privacy_mode:
                    g_privacy_notified = False
            except asyncio.TimeoutError:
                pass
        except asyncio.CancelledError:
            break
        except Exception as e:
            # BUG-66. The connection was opened once, outside this loop, and never reopened. Any
            # drop — a Rust restart, a transient write error, Rust's own 10 s stall timeout —
            # ended governance permanently for the lifetime of the process while printing an
            # error every 2 s forever. Observed live: 1 successful connect followed by 220
            # consecutive `WinError 10053` failures and 24,000+ log lines, while Rust was up and
            # healthy the whole time — a direct probe on :9000 got `ACTION: OK` back immediately.
            #
            # This is the governance tier: the heartbeat carries ai_confidence into
            # guardian_angel's SOS trigger. Losing it silently is precisely the class of failure
            # BUG-26 and BUG-44 were about, and it survived both because they fixed *whether the
            # heartbeat body runs*, not *whether the socket it writes to is still alive*.
            print(f"[Rust Heartbeat Error] {e} — dropping link and reconnecting.")
            _heartbeat_failures += 1
            try:
                if writer is not None:
                    writer.close()
            except Exception:
                pass
            reader, writer = None, None

        if writer is None:
            # Reconnect on the same 2 s clock. Rust is normally already listening (it boots
            # first), so this recovers on the next beat rather than needing a restart.
            reader, writer = await _connect()

        await asyncio.sleep(2.0)

async def zmq_hub_loop():
    print("[ZMQ Hub] Starting background task...")
    pull_socket = zmq_ctx.socket(zmq.PULL)
    pull_socket.bind("tcp://127.0.0.1:5554")
    
    req_socket = zmq_ctx.socket(zmq.REQ)
    req_socket.connect("tcp://127.0.0.1:5555")

    # BUG-44 fix: the :9000 Rust connection and heartbeat send used to be set up and sent from
    # right here, which meant the entire governance heartbeat only ran when a message arrived on
    # this :5554 PULL socket. See rust_heartbeat_loop() below — it now owns that connection on its
    # own independent clock, so governance keeps receiving real data whether or not anything is
    # publishing to this dev-only feed (only mock_cpp_publisher.py ever has; Boot-System.bat does
    # not start it, and neither production vision path — the pybind /ws/stream route nor the
    # standalone exe's UDP :5558 telemetry — publishes here either).
    simulated_time_counter = 0

    while True:
        try:
            msg = await pull_socket.recv_json()
            simulated_time_counter += 1
            print(f"[ZMQ Hub] Received from C++: {msg}")
            
            # MOCK-03: the ADL scene tags are whatever the C++ core actually reported.
            #
            # This block used to splice ["stove", "hot", "on"] into the tag list on loop
            # iterations 10-15 to demonstrate the appliance monitor, and the resulting warning was
            # broadcast to the dashboard and the admin app as a genuine `adl_alert`. It was
            # dormant rather than harmless — nothing but mock_cpp_publisher.py feeds :5554, and
            # Boot-System.bat does not start it — but "unreachable today" is not a safety
            # property, and an operator running the dev publisher would have seen a fabricated
            # hot-stove emergency indistinguishable from a real one.
            #
            # Now behind the repo's existing Honesty flag (DEMO_MODE, see vision.py's BUG-6), and
            # the injected tag says what it is, so even in a demo the alert text carries its own
            # provenance.
            scene_tags = [msg.get("label", "unknown")]
            if _ADL_DEMO_INJECTION and 10 <= simulated_time_counter <= 15:
                scene_tags.extend(["stove", "hot", "on", "DEMO-INJECTED"])

            adl_warning = manager.adl_monitor.check_appliance_state(scene_tags, 40.0)
            if "WARNING" in adl_warning or "CRITICAL" in adl_warning:
                manager.xai.log_reasoning("Triggered ADL Alert", adl_warning)
                print(f"[ADL Monitor] {adl_warning}")
                await manager.broadcast_telemetry(json.dumps({
                    "type": "adl_alert",
                    "severity": "critical" if "CRITICAL" in adl_warning else "warning",
                    "message": adl_warning
                }))
            
            if msg.get("label") in ["bus", "car", "truck"]:
                # [DEPRECATED] UDP Julia physics dispatch removed in Phase 2.
                # The canonical physics dispatch is now handled strictly in process_video_frame
                # via pybind11 to prevent duplicated and inconsistent hazard routing.
                print(f"[ZMQ Hub] Skipped UDP Julia physics dispatch for {msg['label']} (Deprecated path).")
            
            # Use actual CPU usage as proxy for thermal load, for the dashboard's mock-driven
            # cognitive_agents feed below (SC-02 caregiver webhook and the Rust send itself now
            # live in rust_heartbeat_loop(), driven by real per-frame data — see BUG-44 fix).
            real_thermal = psutil.cpu_percent(interval=None) or 40.0

            # Phase 7: Dynamic Agent States based on context
            agent_label = msg.get("label", "unknown")
            
            # BUG-3 fix: Define social_status and social_state before use.
            # Previously these were referenced but never defined, causing silent NameError
            # on every loop iteration (swallowed by the bare except Exception below).
            social_status = f"Monitoring {agent_label}" if agent_label != "unknown" else "Idle"
            social_state = "active" if agent_label != "unknown" else "idle"
            
            msg["cognitive_agents"] = {
                "temporal_planner": {
                    "name": "Temporal Planner",
                    "status": "Step 3: Navigating Hallway",
                    "state": "active"
                },
                "symbiotic_hitl": {
                    "name": "Symbiotic HITL",
                    "status": "Optimal conditions",
                    "state": "active"
                },
                "social_dynamics": {
                    "name": "Social Dynamics",
                    "status": social_status,
                    "state": social_state
                }
            }
            
            # Broadcast to React Dashboard
            await manager.broadcast_telemetry(json.dumps({"type": "telemetry", "data": msg}))
            
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"[ZMQ Hub Error] {e}")
            await asyncio.sleep(1)

if __name__ == "__main__":
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
