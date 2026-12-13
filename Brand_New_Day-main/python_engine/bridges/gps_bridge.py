import serial
import time
import json
import socket
import argparse

# Feature 19: Dual-Band RTK GPS Receiver bridge
# Reads NMEA strings from a physical serial port and forwards GPGGA/GPRMC to the orchestrator UDP.
# RoutingEngine.parse_rtk_gps_nmea reads the fix-quality field to distinguish an RTK fix (4/5)
# from a standard 3-metre fix, which is the whole reason for the dual-band receiver.

def main():
    parser = argparse.ArgumentParser(description="GPS Hardware Bridge")
    parser.add_argument("--port", type=str, default="/dev/ttyUSB0", help="Serial port for GPS module")
    parser.add_argument("--baud", type=int, default=9600, help="Baud rate")
    parser.add_argument("--udp_target", type=str, default="127.0.0.1", help="Target UDP IP")
    parser.add_argument("--udp_port", type=int, default=5558, help="Target UDP Port")
    parser.add_argument("--mock", action="store_true", help="Run in mock mode without physical hardware")
    
    args = parser.parse_args()
    
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    
    print(f"[GPS Bridge] Starting on {args.port} at {args.baud} baud (Mock: {args.mock})")
    
    if args.mock:
        while True:
            # Emit mock NMEA sentence (New Delhi, India)
            nmea = "$GPGGA,123519,2836.834,N,07712.540,E,1,08,0.9,545.4,M,46.9,M,,*47"
            sock.sendto(json.dumps({"type": "gps_raw", "nmea": nmea}).encode('utf-8'), (args.udp_target, args.udp_port))
            time.sleep(1.0)
    else:
        try:
            ser = serial.Serial(args.port, args.baud, timeout=1)
            while True:
                line = ser.readline().decode('ascii', errors='replace').strip()
                if line.startswith("$GP") or line.startswith("$GN"):
                    sock.sendto(json.dumps({"type": "gps_raw", "nmea": line}).encode('utf-8'), (args.udp_target, args.udp_port))
        except Exception as e:
            print(f"[GPS Bridge ERROR] {e}")

if __name__ == "__main__":
    main()
