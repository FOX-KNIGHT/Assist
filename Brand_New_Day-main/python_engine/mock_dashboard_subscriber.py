import zmq
import json

context = zmq.Context()
sub_socket = context.socket(zmq.SUB)
sub_socket.connect("tcp://127.0.0.1:5556")
sub_socket.setsockopt_string(zmq.SUBSCRIBE, "telemetry")

print("[Mock Dashboard] Subscriber listening for telemetry on port 5556...")

try:
    while True:
        msg = sub_socket.recv_string()
        # Message format: "telemetry {...json...}"
        _, json_str = msg.split(" ", 1)
        data = json.loads(json_str)
        
        print("\n--- TELEMETRY UPDATE ---")
        print(f"Object: {data.get('label')}")
        print(f"Position: ({data.get('x')}, {data.get('y')})")
        
        if "julia_physics" in data:
            phys = data["julia_physics"]
            print(">>> PHYSICS ENGINE ALERT <<<")
            print(f"Lethality: {phys.get('lethality_index', 0):.2f}")
            print(f"TTC: {phys.get('ttc_seconds', 0):.2f}s")
            print(f"Critical Threat: {phys.get('critical_threat_flag', False)}")
            
        print("------------------------")
except KeyboardInterrupt:
    print("[Mock Dashboard] Stopping subscriber.")
