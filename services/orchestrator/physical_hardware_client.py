import cv2
import asyncio
import websockets
import json
import time
import threading

async def send_frames(websocket):
    cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        print("[Client Error] Could not open webcam.")
        return
        
    print("[Webcam] Started capturing live frames...")
    
    try:
        while True:
            ret, frame = cap.read()
            if not ret:
                break
                
            # Compress to JPEG
            _, buffer = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
            
            # Send raw bytes to the server
            await websocket.send(buffer.tobytes())
            
            # Wait for 100ms (10 FPS) to not overwhelm the connection
            await asyncio.sleep(0.1)
    except asyncio.CancelledError:
        pass
    finally:
        cap.release()

# Feature 3: Wearable Haptic Belt API Stub
def trigger_haptic_motor(direction_str: str):
    """
    Translates verbal/string directions into physical vibration commands for a BLE belt.
    (Mocked via serial print for demo purposes)
    """
    direction_str = direction_str.lower()
    if "left" in direction_str:
        print("[HAPTIC BELT] -> Buzzing LEFT motor (Pin 4)")
    elif "right" in direction_str:
        print("[HAPTIC BELT] -> Buzzing RIGHT motor (Pin 5)")
    elif "stop" in direction_str or "brace" in direction_str:
        print("[HAPTIC BELT] -> Buzzing ALL motors (Warning!)")
    else:
        print("[HAPTIC BELT] -> Buzzing FRONT motor (Pin 6)")

async def receive_instructions(websocket):
    try:
        while True:
            msg = await websocket.recv()
            print(f"\n[AI Voice/Haptic Command] {msg}")
            # Dispatch to haptic belt
            trigger_haptic_motor(msg)
    except websockets.exceptions.ConnectionClosed:
        print("[Server disconnected]")
    except asyncio.CancelledError:
        pass

async def main():
    uri = "ws://127.0.0.1:8000/ws/stream"
    print(f"Connecting to AI Engine at {uri}...")
    try:
        async with websockets.connect(uri) as websocket:
            print("[Connected] Booting Hardware Layers...")
            # Run both send and receive loops concurrently
            sender_task = asyncio.create_task(send_frames(websocket))
            receiver_task = asyncio.create_task(receive_instructions(websocket))
            
            done, pending = await asyncio.wait(
                [sender_task, receiver_task],
                return_when=asyncio.FIRST_COMPLETED,
            )
            
            for task in pending:
                task.cancel()
    except ConnectionRefusedError:
        print("Connection refused. Is main.py running on port 8000?")

if __name__ == "__main__":
    asyncio.run(main())
