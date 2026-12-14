"""Guards for the native-tier defects found when the C++ core was first built and run.

These are cross-language consistency checks. Every defect below was invisible to the C++ compiler,
invisible to the Python suite, and announced itself at runtime as a SUCCESS one frame before it
failed — so nothing but an assertion tying the two languages together will catch a recurrence.

They read source rather than behaviour on purpose: the behaviour needs MSVC, OpenCV, a 36 MB ONNX
and a camera, none of which the Python CI job has. Reading the two numbers that must agree costs
nothing and catches the exact drift that occurred.
"""

import os
import re

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ENGINE_CPP = os.path.join(REPO, "native", "vision_core", "HybridVisionEngine.cpp")
DOWNLOADER = os.path.join(REPO, "scripts", "download_models.py")


def _read(path):
    if not os.path.isfile(path):
        pytest.skip(f"{os.path.basename(path)} not present in this checkout")
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _inference_blob_size(source):
    """The input size the C++ inference path actually feeds YOLO.

    Deliberately reads the call inside DetectFrame (the one taking `crop`), not the warmup probe,
    because the probe is allowed to differ and the real path is the one the model must match.
    """
    m = re.search(r"blobFromImage\(\s*crop\s*,[^;]*?cv::Size\((\d+),\s*(\d+)\)", source, re.S)
    assert m, "could not find the DetectFrame blobFromImage call in HybridVisionEngine.cpp"
    return int(m.group(1)), int(m.group(2))


class TestYoloExportSizeMatchesInference:
    """BUG-64. `download_models.py` exported at imgsz=640 while the C++ path feeds 416x416.

    YOLO11's C2PSA attention block bakes a fixed Reshape for the export resolution, so the
    mismatched model tripped `computeShapeByReshapeMask` inside `getMemoryShapes()` on the first
    frame — after "Successfully loaded YOLO11s ONNX model" had already been printed — and the
    engine then fell back to HOG/Haar permanently. Following the repo's own documented download
    procedure therefore guaranteed the degraded path.
    """

    def test_exported_size_equals_the_blob_size_the_cpp_feeds(self):
        w, h = _inference_blob_size(_read(ENGINE_CPP))
        downloader = _read(DOWNLOADER)
        m = re.search(r'export\(\s*format\s*=\s*["\']onnx["\']\s*,\s*imgsz\s*=\s*(\d+)', downloader)
        assert m, "could not find the ONNX export call in download_models.py"
        exported = int(m.group(1))
        assert exported == w == h, (
            f"download_models.py exports at imgsz={exported} but HybridVisionEngine feeds "
            f"{w}x{h}. YOLO11 bakes a fixed Reshape for the export size, so this mismatch throws "
            f"on the first frame and silently degrades the engine to HOG/Haar."
        )

    def test_the_blob_is_square(self):
        w, h = _inference_blob_size(_read(ENGINE_CPP))
        assert w == h, "a non-square blob needs a matching non-square export; imgsz takes one int"

    def test_exported_onnx_on_disk_matches_too(self):
        """If a model has actually been exported, check the file itself rather than the script."""
        onnx = pytest.importorskip("onnx")
        path = os.path.join(REPO, "models", "yolo11s.onnx")
        if not os.path.isfile(path):
            pytest.skip("models/yolo11s.onnx not present; run download_models.py")
        w, _ = _inference_blob_size(_read(ENGINE_CPP))
        model = onnx.load(path, load_external_data=False)
        dims = model.graph.input[0].type.tensor_type.shape.dim
        spatial = [d.dim_value for d in dims][-2:]
        assert spatial == [w, w], (
            f"models/yolo11s.onnx expects {spatial} but the C++ path feeds {w}x{w}. "
            f"Re-export: YOLO('models/yolo11s.pt').export(format='onnx', imgsz={w})"
        )


class TestYoloBackendIsProbedNotAssumed:
    """BUG-63. Windows selected DNN_BACKEND_DEFAULT + DNN_TARGET_NPU, which stock OpenCV rejects.

    The rejection happens inside `forward()`'s `validateBackendAndTarget`, NOT in
    `setPreferableTarget` — so the try/catch wrapped around the setters caught nothing. The engine
    printed "Successfully loaded", threw on the first frame, set `m_yoloLoaded = false`
    permanently, and ran HOG/Haar for the session. That is TRD debt #4, the "main ARM porting
    hazard", occurring on a Windows dev machine.
    """

    def test_a_forward_pass_probes_the_target_before_success_is_claimed(self):
        source = _read(ENGINE_CPP)
        assert "probe_forward" in source, (
            "the backend/target probe is gone. setPreferableTarget does not validate; without a "
            "real forward() at load, an unsupported target is only discovered on the first frame."
        )
        # Anchor on the emitting statement, not on any occurrence of the text: the BUG-63 comment
        # quotes the same message, and matching that made this assertion fire on correct code.
        emit = re.search(r'std::cout\s*<<\s*"\[VISION INIT\] Successfully loaded YOLO11s', source)
        assert emit, "the success message is no longer emitted by a std::cout here"
        probe_at = source.index("probe_forward")
        success_at = emit.start()
        assert probe_at < success_at, (
            "success is claimed before the target has been probed — the exact ordering that made "
            "the log say 'Successfully loaded' one frame before YOLO disabled itself."
        )

    def test_there_is_a_cpu_fallback(self):
        source = _read(ENGINE_CPP)
        assert "DNN_TARGET_CPU" in source
        assert "Retrying on DNN_BACKEND_OPENCV" in source, (
            "the CPU retry is gone; on any machine without OpenVINO, YOLO will not run at all"
        )

    def test_total_failure_is_announced_not_silent(self):
        """A silent drop to HOG/Haar is the failure mode the whole block exists to prevent."""
        source = _read(ENGINE_CPP)
        assert "YOLO is UNUSABLE on this machine" in source
        assert "large capability loss" in source
