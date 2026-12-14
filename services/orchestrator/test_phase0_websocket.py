"""Live WebSocket round-trip check.

This is an end-to-end test against a *running* server, not a unit test, yet CI invoked it on every
push with no server started — so it could only ever fail. It also connected to /ws/stream with no
`?token=`, which main.py closes immediately with WS_1008_POLICY_VIOLATION, so it would have failed
even against a healthy backend.

It is now opt-in: set RUN_LIVE_WS_TESTS=1 (and have the stack up) to exercise it. Everything else
in the suite runs without a server.
"""

import asyncio
import base64
import os

import pytest

LIVE = os.environ.get("RUN_LIVE_WS_TESTS") == "1"

pytestmark = pytest.mark.skipif(
    not LIVE,
    reason="Live end-to-end test. Start the stack and set RUN_LIVE_WS_TESTS=1 to run.",
)

# 1x1 black pixel JPEG
DUMMY_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////"
    "////////////////////////////////////////wgALCAABAAEBAREA/8QAFBABAAAAAAAA"
    "AAAAAAAAAAAAAP/aAAgBAQABPxA="
)


@pytest.mark.asyncio
async def test_websocket_rejects_missing_token():
    """SEC-04 regression: the stream endpoint must refuse an unauthenticated client."""
    websockets = pytest.importorskip("websockets")
    try:
        async with websockets.connect("ws://localhost:8000/ws/stream") as ws:
            await ws.send(DUMMY_JPEG)
            with pytest.raises(Exception):
                await asyncio.wait_for(ws.recv(), timeout=5.0)
    except ConnectionRefusedError:
        pytest.fail("No server at ws://localhost:8000. Start the stack before running live tests.")


@pytest.mark.asyncio
async def test_websocket_processes_frame_with_token():
    websockets = pytest.importorskip("websockets")
    key = os.environ.get("DASHBOARD_API_KEY")
    if not key:
        pytest.skip("DASHBOARD_API_KEY not set; cannot authenticate the live socket.")

    uri = f"ws://localhost:8000/ws/stream?token={key}"
    try:
        async with websockets.connect(uri) as websocket:
            await websocket.send(DUMMY_JPEG)
            response = await asyncio.wait_for(websocket.recv(), timeout=10.0)
            assert response is not None
            assert "Action:" in response
    except ConnectionRefusedError:
        pytest.fail("No server at ws://localhost:8000. Start the stack before running live tests.")
