import numpy as np
import cv2
import os

# SC-06: Proper OpenCV Camera Calibration
# Instructions:
# 1. Print a standard OpenCV checkerboard (e.g. 9x6 inner corners)
# 2. Run this script, showing the checkerboard to the webcam at various angles.
# 3. Press 'c' to capture a frame for calibration when the board is detected.
# 4. Press 'q' to finish and generate models/camera_intrinsics.yml

CHECKERBOARD = (9, 6)
SQUARE_SIZE_MM = 25.0

criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.001)

# Prepare object points, like (0,0,0), (1,0,0), (2,0,0) ....,(8,5,0)
objp = np.zeros((CHECKERBOARD[0] * CHECKERBOARD[1], 3), np.float32)
objp[:, :2] = np.mgrid[0:CHECKERBOARD[0], 0:CHECKERBOARD[1]].T.reshape(-1, 2) * SQUARE_SIZE_MM

objpoints = [] 
imgpoints = [] 

cap = cv2.VideoCapture(0)
print("[Calibration] Present 9x6 Checkerboard to camera. Press 'c' to capture, 'q' to quit.")

captured_frames = 0
while True:
    ret, frame = cap.read()
    if not ret: break
    
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    
    # Find the chess board corners
    ret_cb, corners = cv2.findChessboardCorners(gray, CHECKERBOARD, None)
    
    display = frame.copy()
    if ret_cb:
        cv2.drawChessboardCorners(display, CHECKERBOARD, corners, ret_cb)
        
    cv2.imshow('Camera Calibration', display)
    
    key = cv2.waitKey(1) & 0xFF
    if key == ord('c') and ret_cb:
        objpoints.append(objp)
        corners2 = cv2.cornerSubPix(gray, corners, (11, 11), (-1, -1), criteria)
        imgpoints.append(corners2)
        captured_frames += 1
        print(f"[Calibration] Captured {captured_frames} frames.")
    elif key == ord('q'):
        break

cap.release()
cv2.destroyAllWindows()

if captured_frames >= 5:
    print("[Calibration] Calculating intrinsics...")
    ret, mtx, dist, rvecs, tvecs = cv2.calibrateCamera(objpoints, imgpoints, gray.shape[::-1], None, None)
    
    models_dir = os.path.join(os.path.dirname(__file__), "..", "models")
    os.makedirs(models_dir, exist_ok=True)
    out_path = os.path.join(models_dir, "camera_intrinsics.yml")
    
    cv_file = cv2.FileStorage(out_path, cv2.FILE_STORAGE_WRITE)
    cv_file.write("camera_matrix", mtx)
    cv_file.write("dist_coeff", dist)
    cv_file.release()
    
    print(f"[Calibration] Success! Intrinsics saved to {out_path}.")
    print(f"Camera Matrix:\n{mtx}")
else:
    print("[Calibration] Need at least 5 frames to calibrate. Aborting.")
