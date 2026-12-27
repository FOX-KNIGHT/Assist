import os
import time
import json
import socket
import argparse
import random


def _auth_packet(payload: dict) -> bytes:
    body = json.dumps(payload)
    secret = os.environ.get("IPC_SECRET", "")
    prefix = f"AUTH {secret}|" if secret else ""
    return (prefix + body).encode("utf-8")

# Feature 4: Smartphone IMU / Accelerometer bridge (MPU6050)
# Reads I2C/Serial IMU data and forwards to the python orchestrator for fall detection.
# Consumed by ConnectionManager.ingest_imu_sample (GAP-6) via UDP :5558.
# --mock emits a synthetic stream and says so; it is NOT a substitute for the device.

def main():
    parser = argparse.ArgumentParser(description="IMU Hardware Bridge")
    parser.add_argument("--udp_target", type=str, default="127.0.0.1", help="Target UDP IP")
    parser.add_argument("--udp_port", type=int, default=5558, help="Target UDP Port")
    parser.add_argument("--mock", action="store_true", help="Run in mock mode without physical I2C")
    
    args = parser.parse_args()
    
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    print(f"[IMU Bridge] Starting on I2C (Mock: {args.mock})")
    
    if args.mock:
        while True:
            # Emit mock IMU data (normal walking)
            ax = random.uniform(-0.1, 0.1)
            ay = random.uniform(9.7, 9.9) # Gravity roughly 9.8m/s^2 down
            az = random.uniform(-0.1, 0.1)
            sock.sendto(_auth_packet({
                "type": "imu_raw",
                "accel": {"x": ax, "y": ay, "z": az},
                "gyro": {"x": 0.0, "y": 0.0, "z": 0.0}
            }), (args.udp_target, args.udp_port))
            time.sleep(0.05) # 20 Hz
    else:
        try:
            from smbus2 import SMBus
            bus = SMBus(1) # I2C bus 1
            device_addr = 0x68 # MPU6050 I2C address
            # Wake up the MPU-6050
            bus.write_byte_data(device_addr, 0x6B, 0)
            
            def read_word(register):
                high = bus.read_byte_data(device_addr, register)
                low = bus.read_byte_data(device_addr, register + 1)
                val = (high << 8) + low
                if val >= 0x8000:
                    return -((65535 - val) + 1)
                else:
                    return val

            print("[IMU Bridge] Connected to physical I2C MPU6050")
            while True:
                # Raw values, typically scale by 16384 for +/-2g
                ax = read_word(0x3B) / 16384.0 * 9.81
                ay = read_word(0x3D) / 16384.0 * 9.81
                az = read_word(0x3F) / 16384.0 * 9.81
                
                sock.sendto(_auth_packet({
                    "type": "imu_raw",
                    "accel": {"x": ax, "y": ay, "z": az},
                    "gyro": {"x": 0.0, "y": 0.0, "z": 0.0}
                }), (args.udp_target, args.udp_port))
                time.sleep(0.05)
        except ImportError:
            print("[IMU Bridge ERROR] smbus2 not installed.")
        except Exception as e:
            print(f"[IMU Bridge ERROR] I2C hardware failure: {e}")

if __name__ == "__main__":
    main()
