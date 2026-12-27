import os
import time
import json
import socket
import argparse

try:
    import serial
except ImportError:
    serial = None


def _auth_packet(payload: dict) -> bytes:
    body = json.dumps(payload)
    secret = os.environ.get("IPC_SECRET", "")
    prefix = f"AUTH {secret}|" if secret else ""
    return (prefix + body).encode("utf-8")


def main():
    default_port = "COM3" if os.name == "nt" else "/dev/ttyUSB0"
    parser = argparse.ArgumentParser(description="GPS Hardware Bridge")
    parser.add_argument("--port", type=str, default=default_port, help="Serial port for GPS module")
    parser.add_argument("--baud", type=int, default=9600, help="Baud rate")
    parser.add_argument("--udp_target", type=str, default="127.0.0.1", help="Target UDP IP")
    parser.add_argument("--udp_port", type=int, default=5558, help="Target UDP Port")
    parser.add_argument("--mock", action="store_true", help="Run in mock mode without physical hardware")

    args = parser.parse_args()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    print(f"[GPS Bridge] Starting on {args.port} at {args.baud} baud (Mock: {args.mock})")

    if args.mock:
        while True:
            nmea = "$GPGGA,123519,2836.834,N,07712.540,E,1,08,0.9,545.4,M,46.9,M,,*47"
            sock.sendto(_auth_packet({"type": "gps_raw", "nmea": nmea}), (args.udp_target, args.udp_port))
            time.sleep(1.0)
    else:
        if serial is None:
            print("[GPS Bridge ERROR] pyserial not installed.")
            return
        try:
            ser = serial.Serial(args.port, args.baud, timeout=1)
            while True:
                line = ser.readline().decode('ascii', errors='replace').strip()
                if line.startswith("$GP") or line.startswith("$GN"):
                    sock.sendto(_auth_packet({"type": "gps_raw", "nmea": line}), (args.udp_target, args.udp_port))
        except Exception as e:
            print(f"[GPS Bridge ERROR] {e}")

if __name__ == "__main__":
    main()
