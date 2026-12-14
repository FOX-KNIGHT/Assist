import os
import sys
import urllib.request
from huggingface_hub import hf_hub_download

def download_file(url: str, dest: str) -> None:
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
    print()
    print(f"  [OK] Downloaded: {os.path.basename(dest)}")

def main():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, os.path.join(base_dir, "services", "orchestrator"))
    from model_paths import MODELS_DIR, YOLO_ONNX, DEPTH_MODEL
    models_dir = MODELS_DIR

    os.makedirs(models_dir, exist_ok=True)

    print("\n[1/3] Haar Cascade Frontal Face Classifier")
    haar_url = "https://raw.githubusercontent.com/opencv/opencv/master/data/haarcascades/haarcascade_frontalface_default.xml"
    download_file(haar_url, os.path.join(models_dir, "haarcascade_frontalface_default.xml"))

    print("\n[2/3] YOLO11s Object Detection Model")
    yolo_pt_url = "https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11s.pt"
    yolo_pt_dest = os.path.join(models_dir, "yolo11s.pt")
    yolo_onnx_dest = YOLO_ONNX

    download_file(yolo_pt_url, yolo_pt_dest)
    if not os.path.exists(yolo_onnx_dest):
        print("  [EXPORTING] Converting yolo11s.pt → yolo11s.onnx ...")
        from ultralytics import YOLO
        model = YOLO(yolo_pt_dest)
        model.export(format="onnx", imgsz=416)
        print("  [OK] Exported yolo11s.onnx")

    print("\n[3/3] Depth Anything V2 Small")
    if os.path.exists(DEPTH_MODEL):
        print(f"  [SKIP] Already exists: {os.path.basename(DEPTH_MODEL)}")
    else:
        got = hf_hub_download(
            repo_id="onnx-community/depth-anything-v2-small",
            filename="onnx/model.onnx",
            local_dir=models_dir,
            local_dir_use_symlinks=False,
        )
        if got and os.path.exists(got):
            import shutil
            shutil.copy(got, DEPTH_MODEL)
            print(f"  [OK] Installed as {os.path.basename(DEPTH_MODEL)}")

if __name__ == "__main__":
    main()
