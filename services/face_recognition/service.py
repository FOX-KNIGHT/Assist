"""Face Recognition Sidecar Service — BlindAssistant integration.

Runs as a separate FastAPI process on :8001 in its own uv venv.
This isolation is MANDATORY: this service requires Python >= 3.13 and
numpy 2.5.x / opencv 5.x / onnxruntime 1.28, which conflict with the
pinned C++/pybind11 ABI in python_engine/.

IPC contract (from INTEGRATION.md):
  POST /recognize          frame -> match result (advisory only, 500ms timeout)
  POST /enroll             frame -> new provisional person
  POST /approve/{pid}      caregiver approval (makes state "known")
  DELETE /persons/{pid}    remove a person
  GET  /gallery            list all persons
  POST /gallery/save       persist gallery.json

Auth: Bearer IPC_SECRET (same secret as the main python_engine uses).
"""

import base64
import binascii
import hmac
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import cv2
import numpy as np
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Security, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from embedder import Embedder
from gallery import Gallery

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
load_dotenv(Path(__file__).resolve().parents[2] / ".env")
load_dotenv()  # local service/.env override if present

IPC_SECRET = os.environ.get("IPC_SECRET", "")
if not IPC_SECRET or IPC_SECRET == "default_secret":
    raise RuntimeError(
        "CRITICAL: IPC_SECRET missing or insecure. "
        "Set IPC_SECRET in .env (same value as python_engine)."
    )

GALLERY_PATH = Path(os.environ.get("FACE_GALLERY_PATH", str(Path(__file__).resolve().parent / "gallery.json")))

# Joining the FACE-03 diagnostic block; a named constant purely so the
# multi-line log statement stays readable.
NEWLINE = chr(10)

# ---------------------------------------------------------------------------
# State (module-level singletons, initialised at startup)
# ---------------------------------------------------------------------------
_embedder: Embedder | None = None
_embedder_lock = threading.Lock()
_gallery: Gallery | None = None
_MAX_FRAME_B64_CHARS = 10 * 1024 * 1024

# ---------------------------------------------------------------------------
# Startup / shutdown
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _embedder, _gallery
    print("[FACE_SVC] Loading InsightFace buffalo_s (first run downloads ~125 MB)...")
    _embedder = Embedder()
    print("[FACE_SVC] Embedder ready.")
    _gallery = Gallery.load(GALLERY_PATH)
    print(f"[FACE_SVC] Gallery loaded: {len(_gallery.people)} person(s) from {GALLERY_PATH}")
    yield
    # Save gallery on clean shutdown
    if _gallery is not None:
        _gallery.save(GALLERY_PATH)
        print("[FACE_SVC] Gallery saved on shutdown.")


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------
app = FastAPI(
    title="BlindAssistant Face Recognition Service",
    description="InsightFace buffalo_s + caregiver-approval gallery. Advisory only.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
_bearer = HTTPBearer(auto_error=False)


def _require_auth(
    creds: HTTPAuthorizationCredentials = Security(_bearer),
) -> None:
    if creds is None or not hmac.compare_digest(creds.credentials, IPC_SECRET):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing IPC_SECRET bearer token.",
        )


# ---------------------------------------------------------------------------
# Request / Response models
# ---------------------------------------------------------------------------


class FrameRequest(BaseModel):
    """A base64-encoded BGR JPEG frame (as produced by cv2.imencode)."""
    frame_b64: str


class EnrollRequest(BaseModel):
    frame_b64: str
    name: str
    intro_text: str = ""


class MatchResponse(BaseModel):
    state: str          # "known" | "seen" | "unknown"
    pid: str | None
    name: str | None
    score: float
    intro_text: str | None
    approved: bool | None
    # FACE-03. The evidence behind the verdict, so a caller (and the logs, and the
    # dashboard) can see WHY someone was or was not identified. `margin` is None
    # for a single-person gallery, where there is no runner-up to measure against.
    margin: float | None = None
    threshold: float = 0.0
    candidates: list[dict] = []

    # FACE-02. Whether a face was DETECTED at all, separate from whether it was identified.
    #
    # Both "there is nobody in shot" and "there is someone in shot I do not know" used to come
    # back identically as state="unknown", score=0.0. A caller cannot act on that: the
    # auto-enrolment flow has to start a five-second dwell timer for the second case and must
    # never start one for the first, or it would offer to register an empty corridor.
    face_detected: bool = False
    # FACE-05. How many faces the detector found. The multi-person pause needs the COUNT, not just
    # "was there one" — with two strangers in shot the dwell would otherwise prompt about
    # whichever face happened to be largest, and the user has no way to know which one is meant.
    faces_detected: int = 0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _require_ready() -> tuple[Embedder, Gallery]:
    if _embedder is None or _gallery is None:
        raise HTTPException(status_code=503, detail="Face recognition service still initializing.")
    return _embedder, _gallery


def _decode_frame(b64: str) -> np.ndarray:
    """Decode a base64 JPEG to a BGR numpy array with size cap and HTTP 400 on invalid input."""
    if len(b64) > _MAX_FRAME_B64_CHARS:
        raise HTTPException(status_code=413, detail="Image payload exceeds size limit.")
    try:
        raw = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid base64 image payload: {exc}")
    arr = np.frombuffer(raw, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(status_code=400, detail="Could not decode image from base64 payload.")
    return img


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@app.get("/health")
def health():
    return {
        "status": "ok",
        "gallery_size": len(_gallery.people) if _gallery else 0,
        "embedder_ready": _embedder is not None,
    }


@app.post("/recognize", response_model=MatchResponse)
def recognize(req: FrameRequest, _: None = Depends(_require_auth)):
    """Match the largest face in the frame against the gallery.

    Returns state "known" / "seen" / "unknown".
    ADVISORY ONLY — the caller must enforce a timeout and treat any error as
    state="unknown". Never let this call block a safety decision.
    """
    embedder, gallery = _require_ready()
    frame = _decode_frame(req.frame_b64)
    with _embedder_lock:
        _faces = embedder.embed(frame)
    _n_faces = len(_faces)
    embedding = _faces[0][0] if _faces else None
    if embedding is None:
        return MatchResponse(
            state="unknown", pid=None, name=None, score=0.0,
            threshold=gallery.announce_t,
            intro_text=None, approved=None, face_detected=False, faces_detected=0
        )

    d = gallery.match_detail(embedding)
    person = gallery.people.get(d["pid"]) if d["pid"] else None

    # FACE-03: every recognition decision is auditable from the log alone.
    #
    # This exists because the "everyone is Ayush" bug was invisible from the
    # outside: the service returned a confident name and a score, and nothing
    # printed the score next to the threshold it had been compared against.
    # One line showing similarity=619.34 threshold=0.6074 would have ended the
    # investigation before it started.
    lines = [f"[FACE_RECOGNITION] faces={_n_faces} probe_norm={d['probe_norm']}"]
    for c in d["candidates"]:
        lines.append(f"    candidate={c['name']!r} similarity={c['score']}")
    lines.append(
        f"    best={d['name'] or '-'} score={d['score']} "
        f"threshold={d['threshold']} margin={d['margin']} "
        f"decision={d['state'].upper()}"
    )
    print(NEWLINE.join(lines), flush=True)

    return MatchResponse(
        state=d["state"],
        pid=d["pid"],
        name=d["name"],
        score=d["score"],
        intro_text=person.intro_text if person else None,
        approved=person.approved if person else None,
        margin=d["margin"],
        threshold=d["threshold"],
        candidates=d["candidates"],
        # A real face was embedded, whatever the gallery made of it (FACE-02).
        face_detected=True,
        faces_detected=_n_faces,
    )


@app.post("/enroll")
def enroll(req: EnrollRequest, _: None = Depends(_require_auth)):
    """Passively enroll the largest face as a new provisional person.

    The person is added with approved=False. A caregiver must call
    POST /approve/{pid} before the system will announce their name.
    This closes the elder-impersonation vector.
    """
    embedder, gallery = _require_ready()
    clean_name = req.name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Name cannot be empty.")
    frame = _decode_frame(req.frame_b64)
    with _embedder_lock:
        embedding = embedder.embed_one(frame)
    if embedding is None:
        raise HTTPException(
            status_code=422,
            detail="No face detected in the frame. Move closer or improve lighting."
        )

    pid = gallery.new_pid()
    gallery.add(
        pid=pid,
        name=clean_name,
        embedding=embedding,
        intro_text=req.intro_text.strip(),
        approved=False,   # INVARIANT: always False — caregiver must approve
    )
    gallery.save(GALLERY_PATH)
    return {"ok": True, "pid": pid, "name": clean_name, "approved": False}


@app.post("/approve/{pid}")
def approve(pid: str, _: None = Depends(_require_auth)):
    """Caregiver-only: approve a provisionally-enrolled person."""
    _, gallery = _require_ready()
    ok = gallery.approve(pid)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Person {pid!r} not found in gallery.")
    gallery.save(GALLERY_PATH)
    return {"ok": True, "pid": pid}


@app.delete("/persons/{pid}")
def remove_person(pid: str, _: None = Depends(_require_auth)):
    """Remove a person from the gallery entirely."""
    _, gallery = _require_ready()
    if not gallery.remove(pid):
        raise HTTPException(status_code=404, detail=f"Person {pid!r} not found.")
    gallery.save(GALLERY_PATH)
    return {"ok": True, "pid": pid}


@app.get("/gallery")
def get_gallery(_: None = Depends(_require_auth)):
    """List all persons currently in the gallery."""
    _, gallery = _require_ready()
    return {"persons": gallery.all_persons()}


@app.post("/gallery/save")
def save_gallery(_: None = Depends(_require_auth)):
    """Persist gallery.json to disk (auto-saved on enroll/approve/delete too)."""
    _, gallery = _require_ready()
    gallery.save(GALLERY_PATH)
    return {"ok": True, "path": str(GALLERY_PATH)}


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import uvicorn
    host = os.environ.get("FACE_REC_HOST", "127.0.0.1")
    port = int(os.environ.get("FACE_REC_PORT", "8001"))
    uvicorn.run(app, host=host, port=port)
