"""Minimal model downloader (Haar Cascade, YOLO11s ONNX @ 416x416, Depth Anything V2 Small)."""

import os
import shutil
import sys
import urllib.request


def download_file(url: str, dest: str) -> None:
    if os.path.exists(dest) and os.path.getsize(dest) > 0:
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
    print()
    print(f"  [OK] Downloaded: {os.path.basename(dest)}")


def main() -> int:
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, os.path.join(base_dir, "services", "orchestrator"))
    from model_paths import DEPTH_MODEL, MODELS_DIR, YOLO_ONNX

    os.makedirs(MODELS_DIR, exist_ok=True)
    ok = True

    print("\n[1/3] Haar Cascade Frontal Face Classifier")
    haar_url = "https://raw.githubusercontent.com/opencv/opencv/master/data/haarcascades/haarcascade_frontalface_default.xml"
    try:
        download_file(haar_url, os.path.join(MODELS_DIR, "haarcascade_frontalface_default.xml"))
    except Exception as exc:
        print(f"  [ERROR] Haar cascade download failed: {exc}")
        ok = False

    print("\n[2/3] YOLO11s Object Detection Model")
    yolo_pt_url = "https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11s.pt"
    yolo_pt_dest = os.path.join(MODELS_DIR, "yolo11s.pt")
    try:
        download_file(yolo_pt_url, yolo_pt_dest)
        if not os.path.exists(YOLO_ONNX) or os.path.getsize(YOLO_ONNX) == 0:
            print("  [EXPORTING] Converting yolo11s.pt -> yolo11s.onnx (imgsz=416) ...")
            from ultralytics import YOLO
            model = YOLO(yolo_pt_dest)
            model.export(format="onnx", imgsz=416)
            print("  [OK] Exported yolo11s.onnx")
        else:
            print("  [SKIP] yolo11s.onnx already exists.")
    except Exception as exc:
        print(f"  [ERROR] YOLO11s setup failed: {exc}")
        ok = False

    print("\n[3/3] Depth Anything V2 Small")
    if os.path.exists(DEPTH_MODEL) and os.path.getsize(DEPTH_MODEL) > 0:
        print(f"  [SKIP] Already exists: {os.path.basename(DEPTH_MODEL)}")
    else:
        try:
            from huggingface_hub import hf_hub_download
            got = hf_hub_download(
                repo_id="onnx-community/depth-anything-v2-small",
                filename="onnx/model.onnx",
                local_dir=MODELS_DIR,
            )
            if got and os.path.exists(got):
                shutil.move(got, DEPTH_MODEL)
                onnx_dir = os.path.dirname(got)
                if os.path.isdir(onnx_dir) and not os.listdir(onnx_dir):
                    os.rmdir(onnx_dir)
                print(f"  [OK] Installed as {os.path.basename(DEPTH_MODEL)}")
        except Exception as exc:
            print(f"  [ERROR] Depth Anything download failed: {exc}")
            ok = False

    print("\n[SUMMARY]", "All minimal models ready." if ok else "Some minimal models failed.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
