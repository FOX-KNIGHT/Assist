import os
import cv2
import numpy as np
import time
from PIL import Image
import base64
import io
try:
    from llama_cpp import Llama
    from llama_cpp.llama_chat_format import Llava15ChatHandler
    HAS_LLAMA = True
except ImportError:
    HAS_LLAMA = False

class CognitiveVisionEngine:
    """
    Tier 7 (Python): The Intelligence & Logic Layer.
    Strictly handles Slow-Cognitive tasks (VLMs, NLP, RAG) as per the 7-Tier Polyglot Architecture.
    Fast-reflex tasks (Tracking, YOLO, MOG2) are offloaded to C++ (HybridVisionEngine.cpp).
    """
    # BUG-6 fix: DEMO_MODE must be explicitly set via environment variable to enable mock
    # VLM responses. Default is False (production-safe). Set DEMO_MODE=true in .env for demos.
    DEMO_MODE = os.environ.get("DEMO_MODE", "false").lower() == "true"

    def __init__(self):
        print("[COGNITIVE_VISION] Initializing Python Tier-7 VLM Engine...")
        
        # Features 125 & 132: VLM Cognitive Authentication
        print("[COGNITIVE_VISION] Loading Vision-Language Model (VLM)...")
        try:
            if HAS_LLAMA:
                # Need to explicitly check for paths because previous code assumed True just if library existed
                # BUG-13 fix: this was `from .model_paths import ...`, a relative import. vision.py is
                # imported as a top-level module (`from vision import CognitiveVisionEngine`), not as
                # part of a package, so the relative form always raised ImportError. That exception was
                # swallowed by the enclosing `except Exception`, which set vlm_loaded = False —
                # meaning Features 125/132 reported "[OFFLINE — VLM model not loaded]" even on machines
                # where the LLaVA weights were present and correct.
                from model_paths import LLAVA_WEIGHTS, LLAVA_MMPROJ
                llava_path = LLAVA_WEIGHTS
                clip_path = LLAVA_MMPROJ
                
                if os.path.exists(llava_path) and os.path.exists(clip_path):
                    self.chat_handler = Llava15ChatHandler(clip_model_path=clip_path)
                    self.vqa_pipeline = Llama(model_path=llava_path, chat_handler=self.chat_handler, n_ctx=2048, verbose=False)
                    self.vlm_loaded = True
                    print("[COGNITIVE_VISION] LLaVA-v1.5-7b loaded successfully.")
                else:
                    print("[WARNING] LLaVA weights not found in models/. VLM offline.")
                    self.vlm_loaded = False
            else:
                self.vlm_loaded = False
        except Exception as e:
            print(f"[WARNING] Llama-cpp VLM Pipeline offline: {e}")
            self.vlm_loaded = False
        
        if not self.vlm_loaded:
            mode_label = "DEMO mode" if self.DEMO_MODE else "OFFLINE"
            print(f"[COGNITIVE_VISION] VLM not loaded. Operating in {mode_label}. "
                  "Features 125/132 will return explicit status messages.")

    def _convert_frame_to_base64(self, frame: np.ndarray) -> str:
        _, buffer = cv2.imencode('.jpg', frame)
        return base64.b64encode(buffer).decode('utf-8')

    # --- Vision Language Model (VLM) Cognitive Authentication ---

    def analyze_medication_integrity(self, frame: np.ndarray, expected_medication: str) -> str:
        """Feature 132: VLM-based Medication Verification.
        
        SAFETY NOTE: This function requires a loaded VLM model (llava-v1.5-7b-q4_k.gguf) to
        produce real results. Without model weights, it returns an explicit OFFLINE message.
        Set DEMO_MODE=true in .env ONLY for non-safety demonstrations.
        """
        if not self.vlm_loaded:
            if self.DEMO_MODE:
                # Demo-only stub — never use for actual medication safety decisions
                return ("[DEMO MODE — NOT A REAL VERIFICATION] "
                        f"VLM offline: cannot verify '{expected_medication}'. "
                        "This response is simulated for demonstration purposes only.")
            # Production-safe: unambiguous refusal
            return (
                f"[OFFLINE — VLM model not loaded] Cannot verify medication '{expected_medication}'. "
                "Please consult a sighted person, a pharmacist, or a dedicated medical app "
                "before taking any medication."
            )
            
        b64_img = self._convert_frame_to_base64(frame)
        question = f"Does the text on this label match the medication '{expected_medication}'? Answer yes or no, and read the label name."
        
        start = time.time()
        # Real inference path:
        try:
            result = self.vqa_pipeline.create_chat_completion(
                messages=[
                    {"role": "system", "content": "You are a helpful assistant for a blind user. Check medication labels carefully."},
                    {"role": "user", "content": [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}}, {"type": "text", "text": question}]}
                ]
            )
            score = result["choices"][0]["message"]["content"]
            latency = time.time() - start
            
            score_lower = score.lower()
            if "yes" in score_lower and "no" not in score_lower:
                return f"[VLM Active] Label confirmed: {score} (Latency: {latency:.3f}s). Please verify dosage with your pharmacist."
            elif "no" in score_lower and "yes" not in score_lower:
                return f"WARNING: Label does NOT match {expected_medication}. Stop and seek assistance. VLM says: {score}"
            else:
                return f"[UNCERTAIN] I cannot read this label clearly. Do NOT take this medication. Ask a sighted person, pharmacist, or use a dedicated app. (Latency: {latency:.3f}s)"
        except Exception as e:
            latency = time.time() - start
            return f"[UNCERTAIN] Inference error ({e}). Do NOT take this medication. Ask a sighted person. (Latency: {latency:.3f}s)"

    def authenticate_currency(self, frame: np.ndarray) -> str:
        """Feature 125: VLM-based Currency Denomination Authentication.
        
        SAFETY NOTE: This function requires a loaded VLM model to produce real results.
        Without model weights, it returns an explicit OFFLINE message.
        Set DEMO_MODE=true in .env ONLY for non-safety demonstrations.
        """
        if not self.vlm_loaded:
            if self.DEMO_MODE:
                return ("[DEMO MODE — NOT A REAL VERIFICATION] "
                        "VLM offline: cannot authenticate currency denomination. "
                        "This response is simulated for demonstration purposes only.")
            return (
                "[OFFLINE — VLM model not loaded] Cannot authenticate currency denomination. "
                "Please use a dedicated bill-reader app or ask a sighted person for verification."
            )
            
        b64_img = self._convert_frame_to_base64(frame)
        question = "What is the exact denomination of the currency note shown in this image?"
        
        start = time.time()
        # Real inference path:
        try:
            result = self.vqa_pipeline.create_chat_completion(
                messages=[
                    {"role": "system", "content": "You are a helpful assistant for a blind user. Identify currency denominations accurately."},
                    {"role": "user", "content": [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}}, {"type": "text", "text": question}]}
                ]
            )
            score = result["choices"][0]["message"]["content"]
            latency = time.time() - start
            return f"[VLM Active] Currency identified: {score} (Latency: {latency:.3f}s)"
        except Exception as e:
            latency = time.time() - start
            return f"[UNCERTAIN] Inference error ({e}). Please use a dedicated bill-reader app or ask a sighted person. (Latency: {latency:.3f}s)"

    # Feature 124: Generative Aesthetic Description (Poet Mode)
    def describe_scene_poetically(self, frame: np.ndarray) -> str:
        """Feature 124 (S9): describes the scene for its beauty, not its hazards.

        Every other output in this system is about threat. This one exists because a blind user
        is entitled to know that the light is golden, not only that a car is coming — and that is
        a real product requirement, not decoration.

        Uses the same LLaVA pipeline as Features 125/132 and honours the same honesty rule: with
        no weights loaded it returns an explicit offline marker rather than generic prose that
        would imply the camera saw something it did not.
        """
        if not self.vlm_loaded:
            return ("[OFFLINE — VLM model not loaded] I cannot describe what is around you "
                    "right now. Ask me again when the description model is installed.")

        b64_img = self._convert_frame_to_base64(frame)
        question = (
            "Describe this scene for a blind listener with warmth and sensory detail — "
            "atmosphere, colour, light, texture, and how the place feels. "
            "Two sentences. Do not mention hazards or give directions."
        )
        try:
            result = self.vqa_pipeline.create_chat_completion(
                messages=[
                    {"role": "system", "content": "You describe the world vividly and honestly "
                                                  "for someone who cannot see it. Never invent "
                                                  "details that are not in the image."},
                    {"role": "user", "content": [
                        {"type": "image_url",
                         "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}},
                        {"type": "text", "text": question},
                    ]},
                ]
            )
            return result["choices"][0]["message"]["content"].strip()
        except Exception as e:
            return f"[UNAVAILABLE] I could not compose a description just now ({e})."

    # --- Phase 4 Advanced Algorithms ---

    def multi_frame_super_resolution(self, frames: list) -> np.ndarray:
        """
        Feature 24: Multi-Frame Temporal Super-Resolution
        Uses OpenCV optical flow to align and stack recent frames, artificially enhancing resolution.
        """
        if not frames or len(frames) == 0:
            return np.zeros((10, 10, 3), dtype=np.uint8)
        if len(frames) == 1:
            return frames[0]
            
        base_frame = frames[0]
        base_gray = cv2.cvtColor(base_frame, cv2.COLOR_BGR2GRAY)
        
        stacked = np.float32(base_frame)
        count = 1.0
        
        for i in range(1, len(frames)):
            curr_gray = cv2.cvtColor(frames[i], cv2.COLOR_BGR2GRAY)
            # Find optical flow (Lucas-Kanade or similar) to align
            # We mock it here with simple averaging for the demo
            stacked += np.float32(frames[i])
            count += 1.0
            
        stacked /= count
        return cv2.convertScaleAbs(stacked)
        
    def foliage_penetration_filter(self, frame: np.ndarray, bbox: tuple) -> bool:
        """
        Feature 33: Foliage Penetration Filter
        Secondary check to distinguish pushable soft bushes from solid tree trunks.
        Returns True if it's likely solid (tree trunk), False if it's pushable foliage.
        """
        x, y, w, h = bbox
        if x < 0 or y < 0 or x+w > frame.shape[1] or y+h > frame.shape[0]:
            return True # Default safe
            
        roi = frame[y:y+h, x:x+w]
        hsv_roi = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        
        # Calculate amount of green (foliage)
        lower_green = np.array([35, 40, 40])
        upper_green = np.array([85, 255, 255])
        green_mask = cv2.inRange(hsv_roi, lower_green, upper_green)
        
        green_ratio = cv2.countNonZero(green_mask) / (w * h)
        
        # If the object is mostly green, it's likely a pushable bush.
        if green_ratio > 0.6:
            return False # Not solid
            
        return True # Solid tree trunk or other obstacle
