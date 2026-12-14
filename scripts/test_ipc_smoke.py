import zmq
import sys
import json
import time

def main():
    print("Running IPC Smoke Test for Julia Physics Engine...")
    context = zmq.Context()
    socket = context.socket(zmq.REQ)
    
    print("Connecting to tcp://127.0.0.1:5555...")
    socket.connect("tcp://127.0.0.1:5555")
    
    # Set a timeout so we don't hang if Julia isn't running
    socket.setsockopt(zmq.RCVTIMEO, 2000)
    socket.setsockopt(zmq.SNDTIMEO, 2000)
    
    payload = {
        "mass": 1500.0,
        "bbox_w_m": 2.0,
        "bbox_h_m": 1.5,
        "bbox_d_m": 4.0,
        "velocity": 15.0,
        "distance": 10.0
    }
    
    try:
        print(f"Sending payload: {json.dumps(payload)}")
        start = time.time()
        socket.send_json(payload)
        
        reply = socket.recv_json()
        latency = (time.time() - start) * 1000
        print(f"Success! Received reply in {latency:.2f}ms")
        print(f"Reply: {json.dumps(reply, indent=2)}")
        
        if "ttc_seconds" in reply:
            print("IPC Boundary: HEALTHY")
            sys.exit(0)
        else:
            print("IPC Boundary: UNEXPECTED RESPONSE")
            sys.exit(1)
            
    except zmq.error.Again:
        print("Error: Timeout waiting for Julia engine. Is it running?")
        print("IPC Boundary: FAILED")
        sys.exit(1)
    except Exception as e:
        print(f"Error: {e}")
        print("IPC Boundary: FAILED")
        sys.exit(1)

if __name__ == "__main__":
    main()
