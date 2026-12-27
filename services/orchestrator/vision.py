import base64
import os
import re
import threading
import time

import cv2
import numpy as np

from env_config import env_bool, env_int

try:
    import psutil
    HAS_PSUTIL = True
except ImportError:
    psutil = None
    HAS_PSUTIL = False

try:
    from llama_cpp import Llama
    from llama_cpp.llama_chat_format import Llava15ChatHandler
    HAS_LLAMA = True
except (ImportError, OSError, RuntimeError, FileNotFoundError) as _llama_err:
    Llama = None
    Llava15ChatHandler = None
    HAS_LLAMA = False

_MIN_VLM_AVAILABLE_BYTES = int(5.5 * 1024 * 1024 * 1024)


class CognitiveVisionEngine:
    """Tier 7 (Python): Slow-Cognitive VLM Engine (medication, currency, poet mode).

    Safety & Lifecycle Guarantees:
    - Never loads multi-GB LLaVA/CLIP Metal/CUDA weights eagerly at import time unless
      explicitly enabled (`ENABLE_VLM=1` and `VLM_EAGER_LOAD=1`, or `eager=True`).
    - Serializes all native `llama_cpp` loads and inference calls via `self._infer_lock`
      to prevent C++ KV-cache and `_last_image_embed` double-free corruption.
    - When unloaded/offline, returns unambiguous `[OFFLINE ...]` or `[DEMO MODE ...]`
      markers without inventing verifications.
    """

    DEMO_MODE = env_bool("DEMO_MODE", False)

    def __init__(self, *, eager: bool | None = None):
        print("[COGNITIVE_VISION] Initializing Python Tier-7 VLM Engine...")
        self._infer_lock = threading.Lock()
        self.chat_handler = None
        self.vqa_pipeline = None
        self.vlm_loaded = False
        self.last_inference_latency_s: "float | None" = None
        self._load_attempted = False
        self._vlm_enabled = env_bool("ENABLE_VLM", False)
        eager_flag = eager if eager is not None else (
            self._vlm_enabled and env_bool("VLM_EAGER_LOAD", False)
        )
        if eager_flag:
            self.ensure_loaded()
        else:
            mode_label = "DEMO mode" if self.DEMO_MODE else (
                "lazy (will load on first query)" if self._vlm_enabled else "OFFLINE (ENABLE_VLM=0)"
            )
            print(
                f"[COGNITIVE_VISION] VLM {mode_label}. "
                "Features 125/132 will return explicit status messages until loaded."
            )

    def ensure_loaded(self) -> bool:
        """Lazily load LLaVA GGUF + CLIP mmproj under lock with RAM & thread guards."""
        if self.vlm_loaded and self.vqa_pipeline is not None:
            return True
        if not self._vlm_enabled and self._load_attempted:
            return False
        with self._infer_lock:
            if self.vlm_loaded and self.vqa_pipeline is not None:
                return True
            if self._load_attempted:
                return self.vlm_loaded
            self._load_attempted = True
            if not HAS_LLAMA:
                print("[COGNITIVE_VISION] llama-cpp-python unavailable; VLM remains offline.")
                return False
            if HAS_PSUTIL:
                avail = psutil.virtual_memory().available
                if avail < _MIN_VLM_AVAILABLE_BYTES:
                    print(
                        f"[COGNITIVE_VISION] Insufficient free RAM ({avail / (1024**3):.2f} GB "
                        "< 5.50 GB required for LLaVA). Refusing to avoid OOM/Metal abort."
                    )
                    return False
            try:
                from model_paths import LLAVA_MMPROJ, LLAVA_WEIGHTS

                if not (os.path.exists(LLAVA_WEIGHTS) and os.path.exists(LLAVA_MMPROJ)):
                    print("[WARNING] LLaVA weights not found in models/. VLM offline.")
                    return False

                cpu_cnt = os.cpu_count() or 2
                n_threads = max(1, env_int("LLAMA_THREADS", max(1, cpu_cnt // 2)))
                n_gpu_layers = env_int("VLM_GPU_LAYERS", env_int("LLM_GPU_LAYERS", 0))

                chat_handler = Llava15ChatHandler(clip_model_path=LLAVA_MMPROJ, verbose=False)
                vqa_pipeline = Llama(
                    model_path=LLAVA_WEIGHTS,
                    chat_handler=chat_handler,
                    n_ctx=2048,
                    n_threads=n_threads,
                    n_threads_batch=n_threads,
                    n_gpu_layers=n_gpu_layers,
                    verbose=False,
                )
                self.chat_handler = chat_handler
                self.vqa_pipeline = vqa_pipeline
                self.vlm_loaded = True
                print("[COGNITIVE_VISION] LLaVA-v1.5-7b loaded successfully.")
                return True
            except Exception as e:
                print(f"[WARNING] Llama-cpp VLM Pipeline offline: {e}")
                self.chat_handler = None
                self.vqa_pipeline = None
                self.vlm_loaded = False
                return False

    def _convert_frame_to_base64(self, frame: np.ndarray) -> str:
        if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
            raise ValueError("empty or invalid frame")
        ok, buffer = cv2.imencode(".jpg", frame)
        if not ok or buffer is None:
            raise ValueError("cv2.imencode failed")
        return base64.b64encode(buffer).decode("utf-8")

    def _ready_or_lazy(self) -> bool:
        if self.vlm_loaded and self.vqa_pipeline is not None:
            return True
        if self._vlm_enabled and not self._load_attempted:
            return self.ensure_loaded()
        return False

    # --- Vision Language Model (VLM) Cognitive Authentication ---

    def analyze_medication_integrity(self, frame: np.ndarray, expected_medication: str) -> str:
        """Feature 132: VLM-based Medication Verification."""
        if not self._ready_or_lazy():
            if self.DEMO_MODE:
                return (
                    "[DEMO MODE — NOT A REAL VERIFICATION] "
                    f"VLM offline: cannot verify '{expected_medication}'. "
                    "This response is simulated for demonstration purposes only."
                )
            return (
                f"[OFFLINE — VLM model not loaded] Cannot verify medication '{expected_medication}'. "
                "Please consult a sighted person, a pharmacist, or a dedicated medical app "
                "before taking any medication."
            )

        question = (
            f"Does the text on this label match the medication '{expected_medication}'? "
            "Answer yes or no, and read the label name."
        )
        start = time.monotonic()
        try:
            b64_img = self._convert_frame_to_base64(frame)
            with self._infer_lock:
                result = self.vqa_pipeline.create_chat_completion(
                    messages=[
                        {
                            "role": "system",
                            "content": "You are a helpful assistant for a blind user. Check medication labels carefully.",
                        },
                        {
                            "role": "user",
                            "content": [
                                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}},
                                {"type": "text", "text": question},
                            ],
                        },
                    ]
                )
            score = str(result["choices"][0]["message"]["content"]).strip()
            self.last_inference_latency_s = time.monotonic() - start
            score_lower = score.lower()
            has_yes = bool(re.search(r"\byes\b", score_lower))
            has_no = bool(re.search(r"\bno\b", score_lower))
            if has_yes and not has_no:
                return f"[VLM Active] Label confirmed: {score}. Please verify dosage with your pharmacist."
            if has_no and not has_yes:
                return f"WARNING: Label does NOT match {expected_medication}. Stop and seek assistance. VLM says: {score}"
            return (
                "[UNCERTAIN] I cannot read this label clearly. Do NOT take this medication. "
                "Ask a sighted person, pharmacist, or use a dedicated app."
            )
        except Exception as e:
            self.last_inference_latency_s = time.monotonic() - start
            return f"[UNCERTAIN] Inference error ({e}). Do NOT take this medication. Ask a sighted person."

    def authenticate_currency(self, frame: np.ndarray) -> str:
        """Feature 125: VLM-based Currency Denomination Authentication."""
        if not self._ready_or_lazy():
            if self.DEMO_MODE:
                return (
                    "[DEMO MODE — NOT A REAL VERIFICATION] "
                    "VLM offline: cannot authenticate currency denomination. "
                    "This response is simulated for demonstration purposes only."
                )
            return (
                "[OFFLINE — VLM model not loaded] Cannot authenticate currency denomination. "
                "Please use a dedicated bill-reader app or ask a sighted person for verification."
            )

        question = "What is the exact denomination of the currency note shown in this image?"
        start = time.monotonic()
        try:
            b64_img = self._convert_frame_to_base64(frame)
            with self._infer_lock:
                result = self.vqa_pipeline.create_chat_completion(
                    messages=[
                        {
                            "role": "system",
                            "content": "You are a helpful assistant for a blind user. Identify currency denominations accurately.",
                        },
                        {
                            "role": "user",
                            "content": [
                                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}},
                                {"type": "text", "text": question},
                            ],
                        },
                    ]
                )
            score = str(result["choices"][0]["message"]["content"]).strip()
            self.last_inference_latency_s = time.monotonic() - start
            return f"[VLM Active] Currency identified: {score}"
        except Exception as e:
            self.last_inference_latency_s = time.monotonic() - start
            return "[UNCERTAIN] Inference error. Please use a dedicated bill-reader app or ask a sighted person."

    # Feature 124: Generative Aesthetic Description (Poet Mode)
    def describe_scene_poetically(self, frame: np.ndarray) -> str:
        """Feature 124 (S9): describes the scene for its beauty, not its hazards."""
        if not self._ready_or_lazy():
            return (
                "[OFFLINE — VLM model not loaded] I cannot describe what is around you "
                "right now. Ask me again when the description model is installed."
            )

        question = (
            "Describe this scene for a blind listener with warmth and sensory detail — "
            "atmosphere, colour, light, texture, and how the place feels. "
            "Two sentences. Do not mention hazards or give directions."
        )
        start = time.monotonic()
        try:
            b64_img = self._convert_frame_to_base64(frame)
            with self._infer_lock:
                result = self.vqa_pipeline.create_chat_completion(
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "You describe the world vividly and honestly "
                                "for someone who cannot see it. Never invent "
                                "details that are not in the image."
                            ),
                        },
                        {
                            "role": "user",
                            "content": [
                                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}},
                                {"type": "text", "text": question},
                            ],
                        },
                    ]
                )
            self.last_inference_latency_s = time.monotonic() - start
            return str(result["choices"][0]["message"]["content"]).strip()
        except Exception as e:
            self.last_inference_latency_s = time.monotonic() - start
            return f"[UNAVAILABLE] I could not compose a description just now ({e})."

    # --- Phase 4 Classical Helpers ---

    def multi_frame_super_resolution(self, frames: list) -> np.ndarray:
        """[CLASSICAL] Feature 24: multi-frame optical/temporal averaging (not learned SR)."""
        valid = [
            f for f in (frames or [])
            if isinstance(f, np.ndarray) and f.size > 0
        ]
        if not valid:
            return np.zeros((10, 10, 3), dtype=np.uint8)
        if len(valid) == 1:
            return valid[0]

        base = valid[0]
        target_shape = base.shape
        stacked = np.float32(base)
        count = 1.0
        for frame in valid[1:]:
            if frame.shape != target_shape:
                frame = cv2.resize(frame, (target_shape[1], target_shape[0]))
            stacked += np.float32(frame)
            count += 1.0
        stacked /= count
        return cv2.convertScaleAbs(stacked)

    def foliage_penetration_filter(self, frame: np.ndarray, bbox: tuple) -> bool:
        """Feature 33: Distinguish likely foliage (False) from solid obstacles (True)."""
        if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3:
            return True
        try:
            x, y, w, h = (int(v) for v in bbox)
        except (TypeError, ValueError):
            return True
        if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > frame.shape[1] or y + h > frame.shape[0]:
            return True

        roi = frame[y:y + h, x:x + w]
        if roi.dtype != np.uint8:
            roi = np.clip(roi, 0, 255).astype(np.uint8)
        hsv_roi = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        lower_green = np.array([35, 40, 40])
        upper_green = np.array([85, 255, 255])
        green_mask = cv2.inRange(hsv_roi, lower_green, upper_green)
        green_ratio = cv2.countNonZero(green_mask) / float(w * h)
        return green_ratio <= 0.6
