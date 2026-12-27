"""run_server.py — the orchestrator's entrypoint on Windows. BOOT-06.

Use this instead of `python -m uvicorn main:app`. The difference is not cosmetic.

`main.py` sets `WindowsSelectorEventLoopPolicy` at import (its `if sys.platform == 'win32'` block),
because `zmq.asyncio` cannot run on Windows' default ProactorEventLoop — Proactor does not
implement the `add_reader` family pyzmq needs. That line is correct and it is also **dead code
under `python -m uvicorn main:app`**, which is what `Boot-System.bat` used to run:

    uvicorn's CLI builds the event loop (asyncio.run) BEFORE it imports the app module,
    so by the time main.py's policy line executes, the Proactor loop already exists.

Measured, same machine, same FastAPI app:

    python -m uvicorn app:app          ->  ProactorEventLoop
    policy set, then uvicorn.run(...)  ->  _WindowsSelectorEventLoop

The consequence was not a startup failure — the server came up fine and served HTTP — but every
`zmq.asyncio` call raised at runtime:

    RuntimeError: Proactor event loop does not implement add_reader family of methods required
    for zmq. zmq will work with proactor if tornado >= 6.1 can be found.

which takes out the Julia physics dispatch (:5555) and `zmq_hub_loop` (:5554) while the rest of
the system reports itself healthy — the same shape of failure as BOOT-01/02, where a tier was
structurally absent behind a window that looked alive.

Installing `tornado>=6.1` is pyzmq's other documented remedy and also works. This module is
preferred because it needs no extra dependency and it makes the ordering explicit and local,
rather than relying on a transitive package being present for correctness.

Honours HOST/PORT from the environment so `Boot-System.bat` keeps control of the bind address.
`reload` is deliberately NOT enabled: the reloader spawns a subprocess whose loop policy this
module would no longer be setting, reintroducing the bug it exists to fix.
"""

import asyncio
import os
import sys

# MUST run before uvicorn creates the loop, and therefore before `main` is imported.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def main() -> None:
    import uvicorn

    host = os.environ.get("ORCHESTRATOR_HOST") or os.environ.get("HOST") or "127.0.0.1"
    port = int(os.environ.get("ORCHESTRATOR_PORT", "8000"))
    if host == "0.0.0.0":
        print("[BOOT] WARNING: ORCHESTRATOR_HOST=0.0.0.0 exposes unencrypted HTTP/WS on all LAN interfaces. Use TLS or a VPN for remote access.", flush=True)

    # Import the app here rather than passing the "main:app" string: the string form makes uvicorn
    # import it later, and keeping the import on this side means any import-time failure surfaces
    # with a normal traceback instead of inside uvicorn's loader.
    from main import app

    loop_type = type(asyncio.new_event_loop()).__name__
    print(f"[BOOT] Orchestrator on {host}:{port} - event loop: {loop_type}", flush=True)
    if sys.platform == "win32" and "Proactor" in loop_type:
        # Loud, because this is precisely the condition that silently disables the physics tier.
        print("[BOOT] WARNING: Proactor loop is active. zmq.asyncio will fail at runtime "
              "(Julia :5555 and the ZMQ hub :5554). Do not start the system in this state.",
              flush=True)

    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
