"""Face recognition caregiver proxy endpoints (/api/face/* -> :8001)."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth_dep import verify_api_key

router = APIRouter()


def _main():
    import main
    return main


class FaceEnrollRequest(BaseModel):
    frame_b64: str
    name: str
    intro_text: str = ""


async def _face_svc_request(method: str, path: str, payload: dict | None = None) -> dict:
    """Proxy HTTP requests to the face recognition sidecar with status & JSON validation."""
    m = _main()
    try:
        import httpx
        headers = {"Authorization": f"Bearer {m.ipc_secret}"}
        async with httpx.AsyncClient(timeout=3.0) as client:
            if method == "POST":
                resp = await client.post(f"{m._FACE_REC_URL}{path}", json=payload, headers=headers)
            elif method == "DELETE":
                resp = await client.delete(f"{m._FACE_REC_URL}{path}", headers=headers)
            else:
                resp = await client.get(f"{m._FACE_REC_URL}{path}", headers=headers)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Face recognition service unavailable: {exc}")

    try:
        body = resp.json()
    except Exception:
        body = {"detail": resp.text or f"HTTP {resp.status_code}"}

    if resp.status_code >= 400:
        detail = body.get("detail") if isinstance(body, dict) else str(body)
        raise HTTPException(status_code=resp.status_code, detail=detail or f"Sidecar error HTTP {resp.status_code}")
    return body


@router.post("/api/face/enroll", dependencies=[Depends(verify_api_key)])
async def face_enroll(payload: FaceEnrollRequest):
    m = _main()
    if not m._FACE_REC_ENABLED:
        raise HTTPException(status_code=503, detail="Face recognition service is disabled (FACE_REC_ENABLED not set).")
    return await _face_svc_request(
        "POST",
        "/enroll",
        {"frame_b64": payload.frame_b64, "name": payload.name, "intro_text": payload.intro_text},
    )


@router.post("/api/face/approve/{pid}", dependencies=[Depends(verify_api_key)])
async def face_approve(pid: str):
    m = _main()
    if not m._FACE_REC_ENABLED:
        raise HTTPException(status_code=503, detail="Face recognition service is disabled.")
    return await _face_svc_request("POST", f"/approve/{pid}")


@router.delete("/api/face/persons/{pid}", dependencies=[Depends(verify_api_key)])
async def face_delete_person(pid: str):
    """Caregiver-only: remove an enrolled or provisional person from the gallery."""
    m = _main()
    if not m._FACE_REC_ENABLED:
        raise HTTPException(status_code=503, detail="Face recognition service is disabled.")
    return await _face_svc_request("DELETE", f"/persons/{pid}")


@router.get("/api/face/gallery", dependencies=[Depends(verify_api_key)])
async def face_gallery():
    m = _main()
    if not m._FACE_REC_ENABLED:
        return {"persons": [], "note": "Face recognition service disabled."}
    return await _face_svc_request("GET", "/gallery")
