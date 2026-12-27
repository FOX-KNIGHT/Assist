"""thermal_probe.py — a repeatable phone thermal/load experiment (THERMAL-01).

    python tools/thermal_probe.py --minutes 20
    python tools/thermal_probe.py --minutes 5 --label baseline-idle
    python tools/thermal_probe.py --minutes 20 --csv runs/after.csv

Requires only `adb`. The phone does NOT need capture running — an idle run is the control that
makes a capture run interpretable, and taking one is the difference between "the phone gets warm"
and "capture adds N degrees over idle".

What it records, and where each number comes from
-------------------------------------------------
Everything here is read from the device. Nothing is estimated, and if the device does not expose a
value it is written as empty rather than as a zero.

  * `dumpsys thermalservice` — per-zone temperatures (AP, SKIN, BAT, CP, PA, USB) AND each zone's
    `mStatus`. The status is the important one: it is Android's own throttling verdict, so a rising
    status is the device telling you it is throttling rather than us inferring it from a number.
  * `dumpsys battery` — battery temperature in tenths of a degree, plus level, which gives a drain
    rate over a long run.
  * `top -n 1` — CPU% for the capture process, so camera/encode load can be separated from
    whatever else the phone is doing.
  * `/proc/net/tcp` — whether the sensor and audio ports are still bound, which detects a capture
    session that died mid-run. A thermal test that silently stops capturing halfway looks like a
    cooling success.

Why sampling is cheap
---------------------
One `adb shell` round trip per metric per interval, at a 30 s interval by default. That is four
short shell commands every 30 s — it does not meaningfully load the device it is measuring, which
a 1 Hz sampler with `dumpsys batterystats` very much would.

Reading the output
------------------
A rising AP/SKIN temperature with `status=0` throughout means the phone is warm but Android is not
throttling: uncomfortable, not yet a correctness problem. A non-zero status is the point at which
CPU/GPU frequency is actually being reduced, and is what to correlate against frame age and error
counts on the laptop side.
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import subprocess
import sys
import time

ZONES = ("AP", "SKIN", "BAT", "CP", "PA", "USB")
_TEMP_RE = re.compile(r"mValue=([-\d.]+),\s*mType=\d+,\s*mName=(\w+),\s*mStatus=(-?\d+)")


def sh(args, timeout=12):
    """One adb call. Returns '' on any failure — a probe must never crash the experiment."""
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                             encoding="utf-8", errors="ignore")
        return out.stdout or ""
    except Exception:
        return ""


class Probe:
    def __init__(self, serial: str | None):
        self.adb = self._find_adb()
        self.base = [self.adb] + (["-s", serial] if serial else [])

    @staticmethod
    def _find_adb() -> str:
        import shutil
        found = shutil.which("adb")
        if found:
            return found
        candidates = [
            os.path.join(os.environ.get("ANDROID_HOME", ""), "platform-tools", "adb"),
            os.path.join(os.environ.get("ANDROID_SDK_ROOT", ""), "platform-tools", "adb"),
            os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"),
            os.path.expanduser("~/Android/Sdk/platform-tools/adb"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk", "platform-tools", "adb.exe"),
        ]
        for path in candidates:
            if path and os.path.isfile(path):
                return path
        return "adb"

    def shell(self, cmd: str) -> str:
        return sh(self.base + ["shell", cmd])

    def thermal(self) -> tuple[dict, int | None]:
        """Per-zone temperature, and the WORST status across zones (Android's throttling verdict)."""
        text = self.shell("dumpsys thermalservice")
        temps, worst = {}, None
        for value, name, status in _TEMP_RE.findall(text):
            try:
                temps[name] = float(value)
                s = int(status)
            except ValueError:
                continue
            # Zones report 0.0 when unpopulated (SUBBAT does on this handset); a 0.0 reading is
            # "not measured", not "freezing".
            if temps[name] == 0.0:
                temps.pop(name, None)
                continue
            worst = s if worst is None else max(worst, s)
        return temps, worst

    def battery(self) -> tuple[float | None, int | None]:
        text = self.shell("dumpsys battery")
        temp = level = None
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("temperature:") and temp is None:
                try:
                    temp = int(line.split(":")[1]) / 10.0     # tenths of a degree
                except ValueError:
                    pass
            elif line.startswith("level:") and level is None:
                try:
                    level = int(line.split(":")[1])
                except ValueError:
                    pass
        return temp, level

    def cpu_for(self, package: str) -> float | None:
        """Process CPU%, where 100% is one core.

        Parses the standard `top -b` row rather than an `-o` projection: the projection form
        silently produced a first-numeric-field match on the PID on this device, which reported a
        confident 0.0 for a process actually using 24%. Take the row and index the %CPU column.
        """
        text = self.shell("top -n 1 -b")
        for line in text.splitlines():
            if package not in line:
                continue
            parts = line.split()
            # ... S %CPU %MEM TIME+ ARGS  -- %CPU is three fields before TIME+
            for i, tok in enumerate(parts):
                if ":" in tok and "." in tok and i >= 3:      # the TIME+ column, e.g. 2:51.53
                    try:
                        return float(parts[i - 2])
                    except (ValueError, IndexError):
                        break
        return None

    def faults(self, package: str) -> int | None:
        """Minor page faults — a proxy for per-frame allocation churn."""
        text = self.shell("dumpsys cpuinfo")
        for line in text.splitlines():
            if package in line and "faults:" in line:
                try:
                    return int(line.split("faults:")[1].split()[0])
                except (ValueError, IndexError):
                    return None
        return None

    def charging(self) -> bool | None:
        """Charging generates heat independently of compute. A thermal run on USB power is not
        the same experiment as one on battery, and conflating them is how a charging curve gets
        attributed to the camera pipeline."""
        text = self.shell("dumpsys battery")
        for line in text.splitlines():
            t = line.strip()
            if t.startswith("status:"):
                try:
                    return int(t.split(":")[1]) in (2, 5)   # CHARGING or FULL
                except ValueError:
                    return None
        return None

    def ports_bound(self) -> str:
        """'sensor+audio', 'audio', 'sensor' or 'none' — detects a capture session that died."""
        text = self.shell("cat /proc/net/tcp /proc/net/tcp6")
        listening = [line for line in text.splitlines() if " 0A " in line]
        s = "sensor" if any(":2328 " in line for line in listening) else ""
        a = "audio" if any(":2329 " in line for line in listening) else ""
        return "+".join(x for x in (s, a) if x) or "none"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--minutes", type=float, default=20.0)
    ap.add_argument("--interval", type=float, default=30.0)
    ap.add_argument("--serial", default=os.environ.get("ANDROID_SERIAL"))
    ap.add_argument("--package", default="com.blindnav.blind_sensor_bridge")
    ap.add_argument("--label", default="run")
    ap.add_argument("--csv", default=None)
    args = ap.parse_args()

    probe = Probe(args.serial)
    if not probe.shell("echo ok").strip():
        print("No device. Connect the phone (adb devices) and retry.")
        return 1

    rows = []
    print("=" * 86)
    print(f" THERMAL PROBE — {args.label}   {args.minutes:.0f} min @ {args.interval:.0f} s")
    print("=" * 86)
    print(f"  {'t':>6}{'AP':>7}{'SKIN':>7}{'BAT':>7}{'batt°C':>8}{'lvl':>5}"
          f"{'status':>8}{'cpu%':>7}  ports")
    print("  " + "-" * 76)

    started = time.time()
    deadline = started + args.minutes * 60
    while time.time() < deadline:
        t = time.time() - started
        temps, status = probe.thermal()
        btemp, level = probe.battery()
        cpu = probe.cpu_for(args.package)
        ports = probe.ports_bound()

        row = {
            "t_s": round(t, 1),
            "ap_c": temps.get("AP"),
            "skin_c": temps.get("SKIN"),
            "bat_c": temps.get("BAT"),
            "battery_c": btemp,
            "battery_level": level,
            "thermal_status": status,
            "cpu_pct": cpu,
            "ports": ports,
        }
        rows.append(row)

        def f(v, w, d=1):
            return (f"{v:>{w}.{d}f}" if isinstance(v, float) else f"{'':>{w}}") if v is not None \
                else f"{'-':>{w}}"

        print(f"  {t/60:>5.1f}m{f(row['ap_c'],7)}{f(row['skin_c'],7)}{f(row['bat_c'],7)}"
              f"{f(row['battery_c'],8)}{str(level if level is not None else '-'):>5}"
              f"{str(status if status is not None else '-'):>8}{f(cpu,7)}  {ports}")
        sys.stdout.flush()

        remaining = deadline - time.time()
        if remaining <= 0:
            break
        time.sleep(min(args.interval, remaining))

    if not rows:
        return 1

    def series(key):
        return [r[key] for r in rows if isinstance(r[key], (int, float))]

    print()
    print("  " + "-" * 76)
    for key, label in (("ap_c", "AP"), ("skin_c", "SKIN"), ("battery_c", "battery")):
        v = series(key)
        if v:
            print(f"  {label:<9} start {v[0]:5.1f}C   end {v[-1]:5.1f}C   "
                  f"peak {max(v):5.1f}C   rise {v[-1]-v[0]:+5.1f}C")
    st = series("thermal_status")
    if st:
        print(f"  thermal status: max {max(st)}  "
              f"({'NO THROTTLING observed' if max(st) == 0 else 'THROTTLING OBSERVED'})")
    lv = series("battery_level")
    if len(lv) > 1:
        print(f"  battery {lv[0]}% -> {lv[-1]}%  ({lv[-1]-lv[0]:+d} pts over "
              f"{rows[-1]['t_s']/60:.1f} min)")
    ports = {r["ports"] for r in rows}
    print(f"  ports seen: {', '.join(sorted(ports))}"
          f"{'   <-- capture changed state mid-run' if len(ports) > 1 else ''}")

    if args.csv:
        os.makedirs(os.path.dirname(os.path.abspath(args.csv)), exist_ok=True)
        with open(args.csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"  csv -> {args.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
