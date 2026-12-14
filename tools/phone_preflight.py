"""phone_preflight.py — get the phone link up, and refuse to pretend it is up when it is not.

Everything in the phone-bridge path has so far been verified against a synthetic `.bin` written
from `PROTOCOL.md`, decoded by code written from the same `PROTOCOL.md`. That is circular: a
misreading of the spec would make both halves wrong in the same direction and every test would
still pass. This script exists to get a real device into the loop, which is the only thing that
breaks the circle.

It does the mechanical setup and the three checks `INTEGRATION.md` lists under "Before going
live", then hands off. It does not stream anything itself.

    python tools/phone_preflight.py                 # check + forward, print what to run next
    python tools/phone_preflight.py --install       # also install the APK first
    python tools/phone_preflight.py --run           # ... and then exec the bridge process

Exit code is non-zero if the link is not usable, so this can gate a script.
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys

# INTEGRATION.md documents `adb forward tcp:9000 tcp:9000`. Do not follow it here: rust_governance
# binds loopback :9000 for the heartbeat and `main.py` connects to it during startup. Whichever
# starts second loses the port, and if adb wins, Python's heartbeat connects to a phone that
# answers in a wire format it cannot parse — which looks like a Rust fault and is not one.
LOCAL_PORT = 9100
PHONE_PORT = 9000
RUST_PORT = 9000

# AUDIO-07. The laptop-to-phone guidance-audio channel, which needs its OWN forward — the sensor
# forward above carries phone-to-laptop traffic and does nothing for this direction.
#
# This is the mechanical step whose absence produces the exact reported symptom "there is no sound
# on the phone" with every piece of software on both sides working correctly. Both halves of the
# audio path were written, tested and shipped; nothing ever ran the one adb command that connects
# them, because nothing in the setup path mentioned it. Adding it here means the preflight that
# already gates the sensor link now gates the audio link too, instead of leaving it to be
# discovered from a blind user not hearing an obstacle warning.
#
# 9101, not 9001, for the same reason the sensor forward uses 9100 rather than 9000: keep the
# laptop-local end of every phone forward in the 91xx range so a future local service claiming a
# low port can never collide with one of these mappings by coincidence.
LOCAL_AUDIO_PORT = 9101
PHONE_AUDIO_PORT = 9001

APK = os.path.join("build", "app", "outputs", "flutter-apk", "app-debug.apk")


def find_adb() -> str | None:
    """adb is usually installed with the Android SDK but not placed on PATH."""
    found = shutil.which("adb")
    if found:
        return found
    candidates = [
        os.path.join(os.environ.get("ANDROID_HOME", ""), "platform-tools", "adb.exe"),
        os.path.join(os.environ.get("ANDROID_SDK_ROOT", ""), "platform-tools", "adb.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk",
                     "platform-tools", "adb.exe"),
        os.path.expanduser("~/Android/Sdk/platform-tools/adb"),
        os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def find_bridge_repo() -> str | None:
    """The phone-bridge checkout, which owns the app, `receiver.py` and `tools/latency.py`."""
    override = os.environ.get("PHONE_BRIDGE_REPO")
    if override and os.path.isfile(os.path.join(override, "receiver.py")):
        return override
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for rel in (os.path.join("apps", "sensor_bridge"), "blind app", "blind_app", "blind_sensor_bridge"):
        path = os.path.join(repo_root, rel)
        if os.path.isfile(os.path.join(path, "receiver.py")):
            return path
    return None


def run(adb: str, *args: str) -> tuple[int, str]:
    proc = subprocess.run([adb, *args], capture_output=True, text=True)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def port_is_listening(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.25)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--install", action="store_true", help="install the debug APK first")
    parser.add_argument("--run", action="store_true", help="exec the bridge process when ready")
    parser.add_argument("--local-port", type=int, default=LOCAL_PORT)
    args = parser.parse_args(argv)

    print("=" * 74)
    print(" PHONE BRIDGE PRE-FLIGHT")
    print("=" * 74)

    ok = True

    adb = find_adb()
    if not adb:
        print("[FAIL] adb not found. Install Android platform-tools, or set ANDROID_HOME.")
        return 1
    print(f"[ ok ] adb            {adb}")

    repo = find_bridge_repo()
    if not repo:
        print("[FAIL] phone-bridge checkout not found. Set PHONE_BRIDGE_REPO to it.")
        return 1
    print(f"[ ok ] bridge repo    {repo}")

    code, out = run(adb, "devices", "-l")
    devices = [line for line in out.splitlines()[1:]
               if line.strip() and "offline" not in line and "unauthorized" not in line]
    if code != 0 or not devices:
        # Distinguish the two failures. "Unauthorized" means the cable and drivers are fine and
        # one tap is missing; "not attached" means something upstream of that. Reporting both as
        # "no device" sends you debugging USB when the phone is waiting on a dialog.
        if "unauthorized" in out:
            serial = next((l.split()[0] for l in out.splitlines()[1:] if "unauthorized" in l), "?")
            print(f"[FAIL] device {serial} is attached but UNAUTHORIZED.")
            print("       Unlock the phone — there is an 'Allow USB debugging?' dialog waiting.")
            print("       Tick 'Always allow from this computer' and tap Allow, then re-run.")
        elif "offline" in out:
            print("[FAIL] device is attached but OFFLINE. Unplug, replug, and re-run.")
        else:
            print("[FAIL] no device attached.")
            print("       Connect over USB, then enable Developer options -> USB debugging.")
        return 1
    for line in devices:
        print(f"[ ok ] device         {line.strip()}")

    if args.install:
        apk = os.path.join(repo, APK)
        if not os.path.isfile(apk):
            print(f"[FAIL] APK not built: {apk}")
            print(f"       Run:  cd \"{repo}\" && flutter build apk --debug")
            return 1
        print(f"[ .. ] installing     {apk}")
        code, out = run(adb, "install", "-r", apk)
        if code != 0 or "Success" not in out:
            print(f"[FAIL] install failed: {out}")
            return 1
        print("[ ok ] installed")

    # The port check is the whole reason this script exists rather than a one-line adb command.
    if port_is_listening(RUST_PORT):
        print(f"[warn] something is already listening on :{RUST_PORT} — expected, that is Rust")
        print(f"       governance. This is exactly why the forward goes to :{args.local_port}.")
    if args.local_port == RUST_PORT:
        print(f"[FAIL] refusing to forward to :{RUST_PORT}; that port belongs to rust_governance.")
        return 1

    run(adb, "forward", "--remove", f"tcp:{args.local_port}")
    code, out = run(adb, "forward", f"tcp:{args.local_port}", f"tcp:{PHONE_PORT}")
    if code != 0:
        print(f"[FAIL] adb forward failed: {out}")
        return 1
    print(f"[ ok ] forward        localhost:{args.local_port} -> phone:{PHONE_PORT}")

    # AUDIO-07: the guidance-audio forward. A failure here is a warning, not a fatal: sensor
    # capture is fully usable without it and the laptop keeps speaking (AUDIO-04 defaults the
    # output target to "both"), so refusing to proceed would be a worse outcome than a degraded
    # one. It is stated loudly because a silent phone is not something the user can report.
    run(adb, "forward", "--remove", f"tcp:{LOCAL_AUDIO_PORT}")
    code, out = run(adb, "forward", f"tcp:{LOCAL_AUDIO_PORT}", f"tcp:{PHONE_AUDIO_PORT}")
    if code != 0:
        print(f"[warn] guidance-audio forward failed: {out}")
        print(f"       The phone will receive NO spoken guidance. Guidance still plays on this")
        print(f"       laptop (AUDIO_OUTPUT_TARGET defaults to 'both'), so this degrades rather")
        print(f"       than silences — but the phone is the device the user is wearing.")
    else:
        print(f"[ ok ] audio forward  localhost:{LOCAL_AUDIO_PORT} -> "
              f"phone:{PHONE_AUDIO_PORT}")
        print(f"       The phone's AudioPlaybackServer binds :{PHONE_AUDIO_PORT} only while a")
        print(f"       capture session is running, so this forward succeeding does not yet mean")
        print(f"       anything is listening. `python tools/audio_loopback_check.py` confirms.")

    print("-" * 74)
    print(" BEFORE YOU TRUST ANY DATA (INTEGRATION.md, 'Before going live')")
    print("-" * 74)
    print("  1. Start capture in the app, then watch the bridge process banner.")
    print("     It must print  REAL INTRINSICS  — not DERIVED, and never UNAVAILABLE.")
    print("     A derived focal length must not be presented as calibrated.")
    print("  2. clock.camera_matches_sensors must be true. If it is false, camera and IMU")
    print("     timestamps are in different domains and every fusion is silently wrong.")
    print("  3. Measure latency on THIS handset. The figures in LATENCY.md are a Galaxy")
    print("     S23 FE; a different phone changes the whole budget, and that budget is what")
    print("     drives the forward-prediction correction. Budget against the p99, not median.")
    print("-" * 74)

    engine = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "services", "orchestrator")
    bridge = os.path.join("bridges", "phone_bridge_process.py")
    print(" NEXT")
    print(f"   cd \"{engine}\"")
    print(f"   py -3 {bridge} --port {args.local_port} --record walk.bin")
    print(f"   py -3 \"{os.path.join(repo, 'tools', 'latency.py')}\" auto --samples 200")
    print()
    print("   Then, in the orchestrator:  set VISION_SOURCE=phone_bridge")
    print("   Recording a walk.bin is the highest-value thing you can do today: every")
    print("   change after it is testable with --replay and no phone at all.")
    print("=" * 74)

    if args.run:
        os.chdir(engine)
        os.execv(sys.executable, [sys.executable, bridge, "--port", str(args.local_port)])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
