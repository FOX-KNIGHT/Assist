"""Unit and FastAPI integration tests for services/face_recognition (offline-safe)."""

import base64
from pathlib import Path
import sys
import types

import cv2
from fastapi.testclient import TestClient
import numpy as np
import pytest

_SVC_DIR = Path(__file__).resolve().parents[1]
if str(_SVC_DIR) not in sys.path:
    sys.path.insert(0, str(_SVC_DIR))

# Stub insightface Embedder BEFORE importing service so offline/CI environments without
# insightface weights can test the full FastAPI + Gallery + auth stack deterministically.
if "embedder" not in sys.modules:
    _stub = types.ModuleType("embedder")

    class _StubEmbedder:
        def __init__(self, *args, **kwargs):
            self._next_faces: list = []

        def embed(self, bgr_image):
            return list(self._next_faces)

        def embed_one(self, bgr_image):
            return self._next_faces[0][0] if self._next_faces else None

    _stub.Embedder = _StubEmbedder
    sys.modules["embedder"] = _stub

import os  # noqa: E402

os.environ.setdefault("IPC_SECRET", "face_test_secret_nondefault")

import gallery as gallery_mod  # noqa: E402
import service as service_mod  # noqa: E402


def _unit_vec(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(512).astype(np.float32)
    return v / np.linalg.norm(v)


def _dummy_b64_jpeg() -> str:
    img = np.zeros((32, 32, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return base64.b64encode(buf.tobytes()).decode("ascii")


def _headers(secret: str | None = None) -> dict[str, str]:
    tok = secret if secret is not None else service_mod.IPC_SECRET
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture()
def isolated_service(tmp_path, monkeypatch):
    gpath = tmp_path / "gallery.json"
    monkeypatch.setattr(service_mod, "GALLERY_PATH", gpath)
    emb = sys.modules["embedder"].Embedder()
    gal = gallery_mod.Gallery()
    monkeypatch.setattr(service_mod, "_embedder", emb)
    monkeypatch.setattr(service_mod, "_gallery", gal)
    return service_mod.app, emb, gal, gpath


def test_health_and_bearer_auth_enforced(isolated_service):
    app, _, _, _ = isolated_service
    client = TestClient(app)

    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    assert client.get("/gallery").status_code == 401
    assert client.get("/gallery", headers=_headers("wrong-secret")).status_code == 401
    assert client.get("/gallery", headers=_headers()).status_code == 200


def test_enroll_approve_recognize_and_delete_lifecycle(isolated_service):
    app, emb, _, gpath = isolated_service
    client = TestClient(app)
    vec = _unit_vec(42)
    emb._next_faces = [(vec, np.array([2, 2, 20, 20]), 0.99)]

    # 1. Provisional enrollment: approved MUST start False
    r_enroll = client.post(
        "/enroll",
        headers=_headers(),
        json={"frame_b64": _dummy_b64_jpeg(), "name": "Asha", "intro_text": "Neighbor"},
    )
    assert r_enroll.status_code == 200
    body = r_enroll.json()
    assert body["approved"] is False
    pid = body["pid"]
    assert gpath.exists()

    # 2. Provisional recognize reports state='seen' and approved=False
    r_seen = client.post("/recognize", headers=_headers(), json={"frame_b64": _dummy_b64_jpeg()})
    assert r_seen.status_code == 200
    assert r_seen.json()["state"] == "seen"
    assert r_seen.json()["approved"] is False
    assert r_seen.json()["face_detected"] is True

    # 3. Caregiver approval unlocks 'known' state
    r_app = client.post(f"/approve/{pid}", headers=_headers())
    assert r_app.status_code == 200
    r_known = client.post("/recognize", headers=_headers(), json={"frame_b64": _dummy_b64_jpeg()})
    assert r_known.status_code == 200
    assert r_known.json()["state"] == "known"
    assert r_known.json()["name"] == "Asha"

    # 4. Delete removes entry from memory and persists atomically to disk
    r_del = client.delete(f"/persons/{pid}", headers=_headers())
    assert r_del.status_code == 200
    assert client.delete(f"/persons/{pid}", headers=_headers()).status_code == 404
    reloaded = gallery_mod.Gallery.load(gpath)
    assert pid not in reloaded.people
