import os
import subprocess
import time
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

def print_header(title):
    print(f"\n{'='*50}\n {title}\n{'='*50}")

def build_cpp():
    print_header("Step 1: Compiling C++ Vision Module (blind_vision.pyd)")
    python_engine_dir = os.path.join(BASE_DIR, "python_engine")
    
    # Check if pybind11 is installed
    try:
        import pybind11
    except ImportError:
        print("pybind11 not found. Installing...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pybind11"])

    result = subprocess.run([sys.executable, "setup.py", "build_ext", "--inplace"], cwd=python_engine_dir)
    if result.returncode != 0:
        print("ERROR: Failed to compile C++ vision core. Please ensure Visual Studio C++ build tools are installed.")
        return False
    print("SUCCESS: C++ module compiled.")
    return True

def boot_services():
    print_header("Step 2: Booting Microservices")
    
    services = [
        {"name": "Rust Watchdog", "cmd": ["cargo", "run"], "cwd": os.path.join(BASE_DIR, "rust_governance")},
        {"name": "Julia Physics", "cmd": ["julia", "bridge.jl"], "cwd": os.path.join(BASE_DIR, "julia_engine")},
        {"name": "Python Core", "cmd": ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"], "cwd": os.path.join(BASE_DIR, "python_engine")},
        {"name": "React UI", "cmd": ["npm", "run", "dev"], "cwd": os.path.join(BASE_DIR, "ui_dashboard")}
    ]

    processes = []
    
    # Try booting
    for svc in services:
        print(f"Starting {svc['name']}...")
        try:
            # We open them in new windows for visibility on Windows
            if os.name == 'nt':
                p = subprocess.Popen(f"start \"{svc['name']}\" cmd /k \"cd /d {svc['cwd']} && {' '.join(svc['cmd'])}\"", shell=True)
            else:
                p = subprocess.Popen(svc['cmd'], cwd=svc['cwd'])
            processes.append(p)
            time.sleep(2) # Stagger boot
        except Exception as e:
            print(f"Failed to start {svc['name']}: {e}")

    print("\nAll services booted! Check the external console windows for logs.")
    print("Dashboard available at: http://localhost:5173 (or as indicated by Vite)")

if __name__ == "__main__":
    if build_cpp():
        boot_services()
