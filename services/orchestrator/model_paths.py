import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MODELS_DIR = os.path.join(BASE_DIR, "models")

# YOLO Object Detection
YOLO_ONNX = os.path.join(MODELS_DIR, "yolo11s.onnx")
HAAR_CASCADE = os.path.join(MODELS_DIR, "haarcascade_frontalface_default.xml")

# LLaVA VLM (Features 125 & 132)
LLAVA_WEIGHTS = os.path.join(MODELS_DIR, "ggml-model-q4_k.gguf")
LLAVA_MMPROJ = os.path.join(MODELS_DIR, "mmproj-model-f16.gguf")

# Mistral BFT Agent
MISTRAL = os.path.join(MODELS_DIR, "mistral-7b-instruct-v0.2.Q4_K_M.gguf")

# DEPTH-02: Depth Anything V2 Small (ONNX). Class-agnostic near-obstacle detection, for the
# hazards COCO has no class for — walls, doors, steps, kerbs, poles. See depth_estimator.py.
DEPTH_MODEL = os.path.join(MODELS_DIR, "depth_anything_v2_small.onnx")
