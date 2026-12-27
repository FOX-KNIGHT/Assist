"""Cross-platform developer helper to rebuild blind_vision and launch core services.

For full production/field startup (including phone bridge, mic listener, face sidecar,
and .env validation), prefer scripts/boot-mac.sh (macOS/Linux) or scripts/Boot-System.bat (Windows).
"""

import os
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def load_env_file(env_path: Path) -> None:
    if not env_path.is_file():
        return
    for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        os.environ.setdefault(key, val)


def print_header(title: str) -> None:
    print(f"\n{'=' * 50}\n {title}\n{'=' * 50}")


def build_cpp() -> bool:
    print_header("Step 1: Compiling C++ Vision Module (blind_vision)")
    orchestrator_dir = BASE_DIR / "services" / "orchestrator"

    try:
        import pybind11  # noqa: F401
    except ImportError:
        print("pybind11 not found. Install it in the active venv before building blind_vision.")
        return False

    if os.name == "nt" and not os.environ.get("OPENCV_INCLUDE_DIR"):
        candidate = BASE_DIR / "native" / "opencv" / "build"
        if candidate.is_dir():
            os.environ["OPENCV_INCLUDE_DIR"] = str(candidate / "include")
            os.environ.setdefault("OPENCV_LIB_DIR", str(candidate / "x64" / "vc16" / "lib"))

    result = subprocess.run([sys.executable, "setup.py", "build_ext", "--inplace"], cwd=orchestrator_dir)
    if result.returncode != 0:
        print("ERROR: Failed to compile C++ vision core.")
        return False
    print("SUCCESS: C++ module compiled.")
    return True


def boot_services() -> None:
    print_header("Step 2: Booting Core Services")
    load_env_file(BASE_DIR / ".env")

    ipc_secret = os.environ.get("IPC_SECRET", "")
    if not ipc_secret or ipc_secret == "default_secret":
        print("ERROR: Set a non-default IPC_SECRET in .env before starting services.")
        sys.exit(1)

    venv_py = BASE_DIR / "services" / "orchestrator" / ".venv" / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )
    python_cmd = str(venv_py) if venv_py.is_file() else sys.executable

    services = [
        {
            "name": "Rust Watchdog",
            "cmd": ["cargo", "run", "--release"],
            "cwd": BASE_DIR / "native" / "safety_governance",
        },
        {
            "name": "Python Orchestrator",
            "cmd": [python_cmd, "run_server.py"],
            "cwd": BASE_DIR / "services" / "orchestrator",
        },
        {
            "name": "Operator Console",
            "cmd": ["npm.cmd" if os.name == "nt" else "npm", "run", "dev"],
            "cwd": BASE_DIR / "apps" / "console",
        },
    ]

    for svc in services:
        print(f"Starting {svc['name']}...")
        try:
            if os.name == "nt":
                subprocess.Popen(svc["cmd"], cwd=svc["cwd"], creationflags=subprocess.CREATE_NEW_CONSOLE)
            else:
                subprocess.Popen(svc["cmd"], cwd=svc["cwd"])
            time.sleep(2)
        except Exception as exc:
            print(f"Failed to start {svc['name']}: {exc}")

    print("\nCore services launched.")
    print("Operator console: http://localhost:3000")
    print("Caregiver web (/admin): http://127.0.0.1:8000/admin")


if __name__ == "__main__":
    if build_cpp():
        boot_services()
