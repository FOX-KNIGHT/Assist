"""Caregiver admin static web mount (/admin)."""

import os
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles


def mount_admin_ui(app: FastAPI) -> None:
    """Serve Flutter Web caregiver build (`admin_app/build/web`) at /admin."""
    import main

    candidates = [
        os.path.join(main.BASE_DIR_FOR_ADMIN, "apps", "caregiver", "build", "web"),
        os.path.join(main.BASE_DIR_FOR_ADMIN, "admin_app", "build", "web"),
    ]
    for path in candidates:
        if os.path.isdir(path) and os.path.exists(os.path.join(path, "index.html")):
            app.mount("/admin", StaticFiles(directory=path, html=True), name="admin_panel")
            main.logger.info(f"Caregiver admin UI served at /admin from {path}")
            return

    @app.get("/admin", include_in_schema=False)
    async def admin_unavailable():
        return {
            "status": "unavailable",
            "message": "Caregiver web bundle not built yet (expected admin_app/build/web/index.html).",
        }

    main.logger.warning("No built caregiver web bundle found; /admin returns build notice.")
