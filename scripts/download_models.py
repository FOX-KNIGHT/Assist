"""
download_models.py — BlindAssistant Model Asset Downloader

Downloads all required model weights to the /models directory.
Run once before starting the system for the first time.

Usage:
    python download_models.py

Downloads:
    - haarcascade_frontalface_default.xml  (~900 KB)  via urllib
    - yolo11s.onnx                          (~18 MB)   via urllib + ultralytics export
    - llava-v1.5-7b-q4_k.gguf             (~4.1 GB)  via huggingface_hub
    - mmproj-model-f16.gguf                (~624 MB)  via huggingface_hub
    - mistral-7b-instruct-v0.2.Q4_K_M.gguf (~4.1 GB) via huggingface_hub

Total: ~9 GB. Recommended to run overnight on first setup.
huggingface_hub supports automatic resume-on-interrupt.
"""

import os
import sys
import urllib.request


def download_file(url: str, dest: str) -> None:
    """Download a single file via urllib with a progress indicator."""
    if os.path.exists(dest):
        print(f"  [SKIP] Already exists: {os.path.basename(dest)}")
        return
    print(f"  [DOWNLOADING] {os.path.basename(dest)} ...")

    def _progress(count, block_size, total_size):
        if total_size > 0:
            pct = min(count * block_size * 100 / total_size, 100)
            bar = int(pct / 2)
            sys.stdout.write(f"\r    [{'=' * bar}{' ' * (50 - bar)}] {pct:.1f}%")
            sys.stdout.flush()

    urllib.request.urlretrieve(url, dest, reporthook=_progress)
    print()  # newline after progress bar
    print(f"  [OK] Downloaded: {os.path.basename(dest)}")


def download_hf_file(repo_id: str, filename: str, dest_dir: str) -> str:
    """
    Download a file from HuggingFace Hub into dest_dir.
    Uses huggingface_hub which supports resume-on-interrupt and local caching.
    Returns the final path of the downloaded file.
    """
    dest_path = os.path.join(dest_dir, filename)
    if os.path.exists(dest_path):
        print(f"  [SKIP] Already exists: {filename}")
        return dest_path

    try:
        from huggingface_hub import hf_hub_download
    except ImportError:
        print("  [ERROR] huggingface_hub not installed.")
        print("          Run: pip install huggingface_hub")
        print(f"          Then re-run this script to download: {filename}")
        return ""

    print(f"  [DOWNLOADING] {filename} from {repo_id} ...")
    print("  (huggingface_hub will resume automatically if interrupted)")
    try:
        cached_path = hf_hub_download(
            repo_id=repo_id,
            filename=filename,
            local_dir=dest_dir,
            local_dir_use_symlinks=False,
        )
        print(f"  [OK] Downloaded: {filename}")
        return cached_path
    except Exception as e:
        print(f"  [ERROR] Failed to download {filename}: {e}")
        print("  Tip: If rate-limited, set HF_TOKEN environment variable.")
        return ""


def main():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    import sys
    sys.path.insert(0, os.path.join(base_dir, "services", "orchestrator"))
    from model_paths import (MODELS_DIR, YOLO_ONNX, LLAVA_WEIGHTS, LLAVA_MMPROJ,
                             MISTRAL, DEPTH_MODEL)
    models_dir = MODELS_DIR

    os.makedirs(models_dir, exist_ok=True)

    # ------------------------------------------------------------------ #
    # 1. Haar Cascade (fast traditional CV — face blurring / privacy)
    # ------------------------------------------------------------------ #
    print("\n[1/5] Haar Cascade Frontal Face Classifier")
    haar_url = (
        "https://raw.githubusercontent.com/opencv/opencv/master/"
        "data/haarcascades/haarcascade_frontalface_default.xml"
    )
    download_file(haar_url, os.path.join(models_dir, "haarcascade_frontalface_default.xml"))

    # ------------------------------------------------------------------ #
    # 2. YOLO11s  (upgraded from YOLOv8n — better accuracy + speed)
    #    C++ engine loads via OpenCV DNN from models/yolo11s.onnx
    # ------------------------------------------------------------------ #
    print("\n[2/5] YOLO11s Object Detection Model")
    yolo_pt_url = "https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11s.pt"
    yolo_pt_dest = os.path.join(models_dir, "yolo11s.pt")
    yolo_onnx_dest = YOLO_ONNX

    download_file(yolo_pt_url, yolo_pt_dest)

    if not os.path.exists(yolo_onnx_dest):
        print("  [EXPORTING] Converting yolo11s.pt → yolo11s.onnx ...")
        try:
            from ultralytics import YOLO
            model = YOLO(yolo_pt_dest)
            # BUG-64. MUST match the input size the C++ inference path feeds:
            # HybridVisionEngine.cpp:264 does blobFromImage(crop, ..., cv::Size(416, 416)).
            # This exported at 640 and produced a model the C++ core structurally cannot run —
            # YOLO11's C2PSA attention block bakes a fixed Reshape for the export resolution, so a
            # 416x416 blob trips `computeShapeByReshapeMask` inside getMemoryShapes(). The failure
            # surfaces as an OpenCV assertion on the FIRST FRAME, long after "Successfully loaded
            # YOLO11s ONNX model" has been printed, and the engine then permanently falls back to
            # HOG/Haar. Following this script's own instructions therefore guaranteed the degraded
            # path. If the C++ blob size ever changes, change this with it.
            model.export(format="onnx", imgsz=416)
            # Ultralytics exports to the same directory as the .pt file
            exported = os.path.join(models_dir, "yolo11s.onnx")
            if os.path.exists(exported):
                print("  [OK] Exported yolo11s.onnx")
            else:
                print("  [WARN] Export finished but yolo11s.onnx not found at expected path.")
        except ImportError:
            print("  [WARN] ultralytics not installed — cannot auto-export to ONNX.")
            print("         Run: pip install ultralytics")
            print("         Then: python -c \"from ultralytics import YOLO; YOLO('models/yolo11s.pt').export(format='onnx')\"")
        except Exception as e:
            print(f"  [ERROR] ONNX export failed: {e}")
    else:
        print("  [SKIP] yolo11s.onnx already exists.")

    # ------------------------------------------------------------------ #
    # 3. LLaVA-v1.5-7b Main Weights  (~4.1 GB)
    #    Features 125 (currency auth) + 132 (medication verification)
    # ------------------------------------------------------------------ #
    print("\n[3/5] LLaVA-v1.5-7b Main Weights (Features 125 & 132) — ~4.1 GB")
    download_hf_file(
        repo_id="mys/ggml_llava-v1.5-7b",
        filename=os.path.basename(LLAVA_WEIGHTS),
        dest_dir=models_dir,
    )

    # ------------------------------------------------------------------ #
    # 4. LLaVA CLIP Projection Model  (~624 MB)
    #    Required by Llava15ChatHandler alongside the main weights
    # ------------------------------------------------------------------ #
    print("\n[4/5] LLaVA CLIP Projection Model (mmproj) — ~624 MB")
    download_hf_file(
        repo_id="mys/ggml_llava-v1.5-7b",
        filename=os.path.basename(LLAVA_MMPROJ),
        dest_dir=models_dir,
    )

    # ------------------------------------------------------------------ #
    # 5. Mistral-7B-Instruct Q4_K_M  (~4.1 GB)
    #    BFT Agent (agents.py) — replaces facebook/bart-large-mnli NLI
    # ------------------------------------------------------------------ #
    print("\n[5/5] Mistral-7B-Instruct-v0.2-Q4_K_M (BFT Agent) — ~4.1 GB")
    download_hf_file(
        repo_id="TheBloke/Mistral-7B-Instruct-v0.2-GGUF",
        filename=os.path.basename(MISTRAL),
        dest_dir=models_dir,
    )

    # ------------------------------------------------------------------ #
    # 6. Depth Anything V2 Small  (~94 MB)
    #    DEPTH-02: class-agnostic near-obstacle detection. YOLO's COCO classes contain NONE of
    #    wall / door / stairs / step / kerb / pole / pothole, so without this the system cannot
    #    see any hazard that has no COCO label. See python_engine/depth_estimator.py.
    # ------------------------------------------------------------------ #
    print("\n[6/6] Depth Anything V2 Small (near-obstacle detection) - ~94 MB")
    if os.path.exists(DEPTH_MODEL):
        print(f"  [SKIP] Already exists: {os.path.basename(DEPTH_MODEL)}")
    else:
        got = download_hf_file(
            repo_id="onnx-community/depth-anything-v2-small",
            filename="onnx/model.onnx",
            dest_dir=models_dir,
        )
        if got and os.path.exists(got):
            import shutil
            shutil.copy(got, DEPTH_MODEL)
            print(f"  [OK] Installed as {os.path.basename(DEPTH_MODEL)}")

    # ------------------------------------------------------------------ #
    # Summary
    # ------------------------------------------------------------------ #
    print("\n" + "=" * 60)
    print("DOWNLOAD SUMMARY")
    print("=" * 60)
    assets = [
        ("haarcascade_frontalface_default.xml", "Haar Cascade"),
        ("yolo11s.onnx",                        "YOLO11s ONNX"),
        (os.path.basename(LLAVA_WEIGHTS),               "LLaVA-v1.5-7b weights"),
        (os.path.basename(LLAVA_MMPROJ),              "LLaVA CLIP projection"),
        (os.path.basename(MISTRAL), "Mistral-7B-Instruct"),
        (os.path.basename(DEPTH_MODEL), "Depth Anything V2 Small"),
    ]
    all_ok = True
    for filename, label in assets:
        path = os.path.join(models_dir, filename)
        status = "[OK]    " if os.path.exists(path) else "[MISSING]"
        if not os.path.exists(path):
            all_ok = False
        print(f"  {status} {label} ({filename})")

    print()
    if all_ok:
        print("All models present. You can now start the system.")
        print("  Boot: cargo run --release (Rust), julia bridge.jl (Julia), python main.py (Python)")
    else:
        print("Some models are missing. Re-run this script to retry downloads.")
        print("huggingface_hub will resume from where it left off.")


if __name__ == "__main__":
    main()
