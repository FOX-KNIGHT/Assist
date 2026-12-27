"""WebSocket ingress & telemetry broadcast endpoints (/ws/stream, /ws/telemetry)."""

import hmac
import json
import os
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status

router = APIRouter()


def _main():
    import main
    return main


def _extract_ws_token(websocket: WebSocket, query_token: str | None) -> str | None:
    """Prefer query param if present, otherwise parse Authorization: Bearer <token> header."""
    if query_token:
        return query_token
    auth_header = websocket.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return None


def _is_valid_ws_token(websocket: WebSocket, query_token: str | None) -> bool:
    expected_key = os.environ.get("DASHBOARD_API_KEY", "")
    supplied = _extract_ws_token(websocket, query_token) or ""
    if not expected_key or not supplied:
        return False
    return hmac.compare_digest(supplied, expected_key)


_MAX_WS_FRAME_BYTES = 8 * 1024 * 1024  # 8 MB cap to prevent OOM DoS


@router.websocket("/ws/stream")
async def websocket_endpoint(websocket: WebSocket, token: str = None):
    m = _main()
    # Accept first so an invalid/missing credential receives a clean WS 1008 policy close frame.
    await websocket.accept()
    if not _is_valid_ws_token(websocket, token):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    manager = m.get_manager()
    # AR-01 source exclusivity: refuse duplicate raw camera frames when phone_bridge is actively
    # streaming from a physical handset.
    cur_src = manager.vision_sources.current() if getattr(manager, "vision_sources", None) else None
    if getattr(cur_src, "name", None) == "phone_bridge" and not getattr(cur_src, "is_stalled", True):
        m.logger.warning("[/ws/stream] Rejected duplicate client frame stream while phone_bridge is active (AR-01).")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    manager.active_connections.append(websocket)
    print("Client connected for streaming.")
    try:
        while True:
            data = await websocket.receive_bytes()
            if len(data) > _MAX_WS_FRAME_BYTES:
                m.logger.warning(f"[/ws/stream] Rejected oversized frame ({len(data)} bytes).")
                await websocket.close(code=status.WS_1009_MESSAGE_TOO_BIG)
                return
            manager._last_frame_jpeg = data
            result, blurred_bytes, telemetry_dict = await manager.process_video_frame(data)
            await manager.broadcast_frame(blurred_bytes)
            if telemetry_dict:
                await manager.broadcast_telemetry(json.dumps(telemetry_dict))
            await websocket.send_text(f"Action: {result}")
    except WebSocketDisconnect:
        pass
    except Exception as e:
        m.logger.error(f"[/ws/stream] Unexpected error, closing connection: {type(e).__name__}: {e}", exc_info=True)
    finally:
        manager.disconnect(websocket)


@router.websocket("/ws/telemetry")
async def websocket_telemetry_endpoint(websocket: WebSocket, token: str = None):
    m = _main()
    await websocket.accept()
    if not _is_valid_ws_token(websocket, token):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    manager = m.get_manager()
    manager.telemetry_connections.append(websocket)
    for entry in m.system_log_hub.recent():
        try:
            await websocket.send_text(json.dumps(entry))
        except Exception:
            break
    # Push initial spatial state if one exists so late-joining dashboards render immediately.
    if m._last_spatial:
        try:
            await websocket.send_text(json.dumps({"type": "spatial_snapshot", "data": m._last_spatial, "ts": time.time()}))
        except Exception:
            pass
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception as e:
        m.logger.error(f"[/ws/telemetry] Unexpected error, closing connection: {type(e).__name__}: {e}", exc_info=True)
    finally:
        manager.disconnect_telemetry(websocket)
