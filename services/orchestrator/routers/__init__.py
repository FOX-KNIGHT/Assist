"""Modular FastAPI routers decomposed cleanly from main.py."""

from fastapi import FastAPI

from routers.admin import mount_admin_ui
from routers.face import router as face_router
from routers.navigation import router as navigation_router
from routers.spatial import router as spatial_router
from routers.system import router as system_router
from routers.vision_ws import router as vision_ws_router
from routers.voice import router as voice_router


def register_routers(app: FastAPI) -> None:
    """Attach all HTTP, WebSocket, and static admin routers to the FastAPI app."""
    app.include_router(vision_ws_router)
    app.include_router(system_router)
    app.include_router(voice_router)
    app.include_router(navigation_router)
    app.include_router(spatial_router)
    app.include_router(face_router)
    mount_admin_ui(app)
