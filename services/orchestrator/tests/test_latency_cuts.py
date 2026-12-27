"""Regression tests for the LATENCY-05..07 / GPU-01 latency work.

Each test pins a contract that, if it regresses, silently restores a multi-second stall or a
silent perception outage — the two failure modes that made the pipeline unusable at 3-5 fps. They
are deliberately narrow and do not require a GPU, a phone, or a running Julia/Rust tier.
"""

import asyncio
import concurrent.futures
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np
import pytest


# =================================================================================================
# GPU-01 — the CUDA detector stands in for the C++ core
# =================================================================================================

class TestGpuDetectorContract:
    """The detector must produce the same dict shape the C++ wrapper does, because ~20 call sites
    in main.py read those keys directly and a missing one degrades silently rather than raising."""

    def test_reproduces_cpp_mass_table(self):
        from gpu_detector import estimate_dynamic_mass
        # KinematicsEngine.cpp:73-83
        assert estimate_dynamic_mass("car") == 1500.0
        assert estimate_dynamic_mass("truck") == 3000.0
        assert estimate_dynamic_mass("bus") == 5000.0
        assert estimate_dynamic_mass("motorcycle") == 200.0
        assert estimate_dynamic_mass("person") == 75.0
        # 0.0 is the "unknown, let Julia interpolate" sentinel, not a missing value.
        assert estimate_dynamic_mass("traffic light") == 0.0

    def test_mass_lookup_is_substring_like_the_cpp(self):
        """The C++ uses `find(...) != npos`, not equality. Feature 21 rewrites COCO labels
        ('motorcycle' -> 'two-wheeler'), so the two engines must agree on invented labels."""
        from gpu_detector import estimate_dynamic_mass, known_physical_height_m
        assert estimate_dynamic_mass("motorbike") == 200.0      # matches the "bike" arm
        assert known_physical_height_m("parked car") == 1.4

    def test_threat_scale_matches_cpp_enum(self):
        """ThreatLevel is LOW=0..CRITICAL=3 (KalmanTracker.h:12-17) and main.py tests
        `hazard_level >= 3`. An off-by-one here changes how much traffic reaches Julia."""
        from gpu_detector import evaluate_threat
        assert evaluate_threat(ttc=1.0, depth_z=5.0, lateral_x=0.3) == 3   # CRITICAL
        assert evaluate_threat(ttc=2.5, depth_z=5.0, lateral_x=0.8) == 2   # HIGH
        assert evaluate_threat(ttc=99.9, depth_z=2.0, lateral_x=0.5) == 1  # MEDIUM
        assert evaluate_threat(ttc=99.9, depth_z=40.0, lateral_x=3.0) == 0  # LOW

    def test_pinhole_depth_matches_cpp_formula(self):
        """KinematicsEngine.cpp:33 — depth = (known_height * focal) / box_height."""
        from gpu_detector import known_physical_height_m, DEFAULT_FOCAL_LENGTH_PX
        expected = (known_physical_height_m("person") * DEFAULT_FOCAL_LENGTH_PX) / 200.0
        assert abs(expected - (1.5 * 520.0 / 200.0)) < 1e-6

    @pytest.mark.skipif(not os.path.exists(
        os.path.join(os.path.dirname(__file__), "..", "..", "models", "yolo11s.onnx")),
        reason="yolo11s.onnx not downloaded")
    def test_detects_and_emits_every_key_main_py_reads(self):
        from gpu_detector import GpuVisionEngine
        from model_paths import YOLO_ONNX
        import cv2

        engine = GpuVisionEngine(YOLO_ONNX)
        img = np.random.randint(0, 255, (480, 640, 3), dtype=np.uint8)
        jpeg = cv2.imencode(".jpg", img)[1].tobytes()
        dets, blurred = engine.process_frame(jpeg, 0.033)

        # The 2-tuple contract MockBlindVision documents (BUG-15) and main.py:937 unpacks.
        assert isinstance(dets, list)
        assert blurred == jpeg

        # Every key read anywhere in _process_video_frame_inner.
        required = {"id", "label", "x", "y", "width", "height", "confidence", "velocity",
                    "hazard_level", "time_to_collision", "mass", "depth_m", "lateral_m"}
        for det in dets:
            assert required <= set(det), f"missing {required - set(det)}"
            assert len(det["velocity"]) == 3

    def test_undecodable_frame_degrades_to_the_mock_contract(self):
        """A corrupt JPEG must return the empty 2-tuple, never raise — the capture loop treats an
        exception here as a frame fault and would otherwise log-and-sleep 100 ms per frame."""
        from gpu_detector import GpuVisionEngine
        from model_paths import YOLO_ONNX
        if not os.path.exists(YOLO_ONNX):
            pytest.skip("yolo11s.onnx not downloaded")
        engine = GpuVisionEngine(YOLO_ONNX)
        dets, out = engine.process_frame(b"not a jpeg", 0.033)
        assert dets == []
        assert out == b"not a jpeg"


# =================================================================================================
# LATENCY-05 — the BFT consensus vote must never block the frame path
# =================================================================================================

class _StubOrchestrator:
    """Stands in for AgentOrchestrator. `delay` simulates the three sequential Mistral-7B
    generations the real one runs (agents.py:99)."""

    def __init__(self, approved=True, delay=0.0):
        self.approved = approved
        self.delay = delay
        self.calls = 0

    def multi_prompt_consistency_agent(self, action):
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        return self.approved


def _bft_harness(orchestrator):
    """Bind the real ConnectionManager methods to a bare object.

    Importing main.py constructs the whole orchestrator (LLaVA, Chroma, audio) at module scope, so
    the methods are exercised against a minimal stub instead. The methods under test touch only
    the four attributes set up here.
    """
    import main

    class _H:
        pass

    h = _H()
    h.agent_orchestrator = orchestrator
    h._bft_verdicts = {}
    h._bft_inflight = set()
    h._bft_last_dispatch = 0.0
    h._bft_tasks = set()
    # LATENCY-09: votes run on a dedicated single-thread pool, never the default one the
    # detector uses.
    h._bft_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    h._BFT_CACHE_TTL_S = main.ConnectionManager._BFT_CACHE_TTL_S
    h._BFT_MIN_INTERVAL_S = 0.0          # disable the rate floor for deterministic tests
    h._bft_key = main.ConnectionManager._bft_key
    h._bft_consult = main.ConnectionManager._bft_consult.__get__(h)
    return h


class TestBftIsAsynchronous:

    def test_consult_returns_immediately_and_does_not_block(self):
        """The whole point: a 2-second vote must not cost the frame 2 seconds."""
        async def scenario():
            h = _bft_harness(_StubOrchestrator(approved=True, delay=2.0))
            t0 = time.perf_counter()
            verdict = h._bft_consult("Proceed forward")
            elapsed = time.perf_counter() - t0
            assert verdict is None, "first consult must not have a verdict yet"
            assert elapsed < 0.05, f"consult blocked for {elapsed:.3f}s"
            return h

        h = asyncio.run(scenario())
        assert h is not None

    def test_rejection_is_sticky_once_the_vote_returns(self):
        async def scenario():
            h = _bft_harness(_StubOrchestrator(approved=False))
            assert h._bft_consult("Cross the road") is None    # schedules
            for _ in range(50):                                 # let the task run
                await asyncio.sleep(0.01)
                if h._bft_verdicts:
                    break
            return h._bft_consult("Cross the road")

        assert asyncio.run(scenario()) is False

    def test_identical_action_is_not_voted_on_twice_concurrently(self):
        """At 30 fps an ungated re-dispatch would spawn dozens of concurrent 7B generations."""
        async def scenario():
            stub = _StubOrchestrator(approved=True, delay=0.5)
            h = _bft_harness(stub)
            for _ in range(30):
                h._bft_consult("Proceed forward")
            await asyncio.sleep(0.05)
            return stub.calls

        assert asyncio.run(scenario()) == 1

    def test_key_ignores_appended_per_frame_annotation(self):
        """Actions accumulate '| [Julia Physics: ...]' decoration, which differs every frame. If
        the cache keyed on the raw string it would never hit and every frame would re-vote."""
        import main
        k = main.ConnectionManager._bft_key
        assert k("Proceed forward | [Julia Physics: TTC=1.3s]") == k("Proceed forward | [drift]")

    def test_infrastructure_failure_does_not_cache_a_verdict(self):
        """A crashed llama.cpp must not be recorded as either approval or rejection."""
        class _Boom:
            def multi_prompt_consistency_agent(self, action):
                raise RuntimeError("llama.cpp died")

        async def scenario():
            h = _bft_harness(_Boom())
            h._bft_consult("Proceed forward")
            for _ in range(50):
                await asyncio.sleep(0.01)
                if not h._bft_inflight:
                    break
            return h._bft_verdicts

        assert asyncio.run(scenario()) == {}


# =================================================================================================
# LATENCY-07 — the Julia circuit breaker
# =================================================================================================

class TestJuliaCircuitBreaker:

    def test_open_breaker_returns_immediately_without_paying_the_timeout(self):
        import main

        main._julia_consecutive_failures = main._JULIA_BREAKER_THRESHOLD
        main._julia_breaker_opened_at = time.time()
        try:
            t0 = time.perf_counter()
            reply = asyncio.run(main.julia_request({"type": "ttc"}, timeout_ms=500))
            elapsed = time.perf_counter() - t0
            assert reply["status"] == "unavailable"
            assert reply["detail"] == "circuit breaker open"
            # The point of the breaker: microseconds, not the 500 ms budget.
            assert elapsed < 0.05, f"breaker still paid {elapsed:.3f}s"
        finally:
            main._julia_consecutive_failures = 0
            main._julia_breaker_opened_at = 0.0

    def test_breaker_opens_only_after_repeated_failures(self):
        """One timeout is normal under a JIT recompile (bridge.jl warms in ~360 ms); opening on a
        single strike would shed physics every time Julia hiccups."""
        import main
        assert main._JULIA_BREAKER_THRESHOLD >= 3

    def test_cooldown_allows_a_probe_through(self):
        import main

        main._julia_consecutive_failures = main._JULIA_BREAKER_THRESHOLD
        main._julia_breaker_opened_at = time.time() - (main._JULIA_BREAKER_COOLDOWN_S + 1.0)
        try:
            # Nothing is listening on :5555 in the test environment, so this takes the timeout
            # path — what matters is that it was ATTEMPTED rather than short-circuited.
            reply = asyncio.run(main.julia_request({"type": "ttc"}, timeout_ms=20))
            assert reply["detail"] != "circuit breaker open" if "detail" in reply else True
        finally:
            main._julia_consecutive_failures = 0
            main._julia_breaker_opened_at = 0.0


# =================================================================================================
# LATENCY-06 — episodic memory is not re-embedded on every frame
# =================================================================================================

def test_scene_write_is_gated_on_a_changed_cue_set():
    """Pins the gate itself. Without it, `process_scene` spawned a thread per frame (~30/s), each
    embedding + writing to Chroma + scanning a 1000-row collection."""
    import inspect
    import main

    src = inspect.getsource(main.ConnectionManager._process_video_frame_inner)
    body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "_last_scene_signature" in body
    idx = body.index("process_scene")
    window = body[max(0, idx - 500):idx]
    assert "scene_signature" in window, "process_scene is no longer behind the change gate"
    # The time floor is the half that actually mattered. A change-only gate fires hardest while
    # the user is walking — measured live, that collapsed the pipeline from 26 fps to 8 fps
    # because each write costs ~836 ms of background CPU (760 ms embedding + 76 ms eviction).
    assert "RAG_SCENE_MIN_INTERVAL_S" in window, "the scene write time floor is gone"
    assert main.RAG_SCENE_MIN_INTERVAL_S >= 1.0


def test_capacity_eviction_keeps_headroom():
    """Evicting only the overflow makes every write past the cap pay a full collection scan."""
    import main
    assert main.ConnectionManager  # module imports
    from rag import RAGOrchestrator
    assert RAGOrchestrator.CAPACITY_EVICT_TO < 1.0, (
        "eviction must leave headroom, or the sweep runs on every single write")


# =================================================================================================
# BOOT-06 / LATENCY-09 — launcher and executor isolation
# =================================================================================================

class TestBootEntrypoint:
    """`python -m uvicorn main:app` builds the event loop BEFORE importing the app, so main.py's
    `set_event_loop_policy` never takes effect and every zmq.asyncio call raises at runtime. These
    pin the fix rather than the symptom, because the symptom only appears under the real launcher.
    """

    def test_launcher_does_not_use_module_uvicorn(self):
        import io
        import os
        bat = os.path.join(os.path.dirname(__file__), "..", "..", "Boot-System.bat")
        if not os.path.exists(bat):
            pytest.skip("Boot-System.bat not present")
        src = io.open(bat, encoding="utf-8", errors="surrogateescape").read()
        assert "-m uvicorn main:app" not in src, (
            "Boot-System.bat is back on `python -m uvicorn main:app`, which creates the event "
            "loop before importing main.py — reintroducing the Proactor/zmq failure (BOOT-06). "
            "Launch run_server.py instead.")
        assert "run_server.py" in src

    def test_run_server_sets_policy_before_importing_main(self):
        """Order is the whole fix: the policy call must precede any import that pulls in uvicorn
        or main, or it is dead code again."""
        import inspect
        import io
        import os
        path = os.path.join(os.path.dirname(__file__), "..", "run_server.py")
        src = io.open(path, encoding="utf-8").read()
        body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
        policy_at = body.index("set_event_loop_policy")
        assert "from main import app" not in body[:policy_at], \
            "main is imported before the loop policy is set"
        assert "import uvicorn" not in body[:policy_at], \
            "uvicorn is imported before the loop policy is set"

    def test_bft_uses_a_dedicated_executor_not_the_default_pool(self):
        """The detector runs on the default pool via run_in_executor(None, ...). A multi-second
        llama.cpp vote submitted to that same pool can queue frames behind it."""
        import inspect
        import main
        src = inspect.getsource(main.ConnectionManager._bft_consult)
        body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
        assert "run_in_executor(\n" in body or "run_in_executor(" in body
        assert "_bft_executor" in body, "the vote is back on the default executor"
        assert "run_in_executor(None" not in body

    def test_llama_thread_count_is_capped(self):
        """Unbounded n_threads lets a background vote saturate every core and starve the CPU half
        of the frame path (decode, letterbox, NMS, tracker)."""
        import inspect
        import agents
        src = inspect.getsource(agents._lazy_load_models)
        body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
        assert "n_threads" in body, "llama.cpp thread count is uncapped again"


# =================================================================================================
# DEPTH-01 / UX-01..05 — the live head-mounted-use pass
# =================================================================================================

class TestDepthUsesRealIntrinsics:

    def test_set_intrinsics_changes_depth_and_flags_it(self):
        """A guessed focal biases every distance OUTWARDS, which hides near hazards."""
        from gpu_detector import GpuVisionEngine, DEFAULT_FOCAL_LENGTH_PX
        from model_paths import YOLO_ONNX
        if not os.path.exists(YOLO_ONNX):
            pytest.skip("yolo11s.onnx not downloaded")
        eng = GpuVisionEngine(YOLO_ONNX)
        assert eng.intrinsics_are_real is False
        assert eng.focal_y == DEFAULT_FOCAL_LENGTH_PX

        # The S23 FE's real values at 640x480 (blind app/README.md).
        eng.set_intrinsics(450.76, 450.33, 319.19, 640)
        assert eng.intrinsics_are_real is True
        assert eng.focal_y == 450.33
        assert eng.principal_x == 319.19
        # Real focal is SMALLER than the fallback, so real depths must come out SHORTER.
        assert eng.focal_y < DEFAULT_FOCAL_LENGTH_PX

    def test_rejects_nonsense_intrinsics(self):
        from gpu_detector import GpuVisionEngine, DEFAULT_FOCAL_LENGTH_PX
        from model_paths import YOLO_ONNX
        if not os.path.exists(YOLO_ONNX):
            pytest.skip("yolo11s.onnx not downloaded")
        eng = GpuVisionEngine(YOLO_ONNX)
        eng.set_intrinsics(0.0, 0.0, 0.0, 640)      # a header with no usable intrinsics
        assert eng.intrinsics_are_real is False
        assert eng.focal_y == DEFAULT_FOCAL_LENGTH_PX

    def test_orchestrator_does_not_rescale_already_output_intrinsics(self):
        """`source.intrinsics()` has already applied the header's `intrinsics_output` model.
        Rescaling it again squares the scale factor — the mistake vision_source warns about."""
        import inspect
        import main
        src = inspect.getsource(main.ConnectionManager.poll_phone_streams)
        body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
        assert "set_intrinsics" in body
        # A rescale may only happen inside a guard comparing the frame size to the intrinsics size.
        if "rescaled_to" in body:
            assert "_frame_w" in body and "intr.width" in body


class TestSpeechBehaviour:

    def test_routine_guidance_does_not_reconfirm_by_default(self):
        """UX-02: 'everything is fine' needs saying once, not every 8 seconds."""
        import main
        assert main.ROUTINE_RECONFIRM_S == 0

    def test_hazard_reconfirm_is_preserved(self):
        """The 8 s cadence must survive for urgency >= 3, or a persisting hazard goes silent."""
        import inspect
        import main
        src = inspect.getsource(main.ConnectionManager._process_video_frame_inner)
        body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
        assert "8.0 if urgency >= 3 else ROUTINE_RECONFIRM_S" in body

    def test_stale_frames_are_not_spoken_about_but_critical_still_is(self):
        import inspect
        import main
        assert main.SPEECH_MAX_FRAME_AGE_MS > 0
        src = inspect.getsource(main.ConnectionManager._process_video_frame_inner)
        body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
        assert "SPEECH_MAX_FRAME_AGE_MS" in body
        assert "frame_stale and urgency < _crit_u" in body, "a stale CRITICAL alert must still speak"

    def test_speech_rate_is_slower_than_pyttsx3_default(self):
        import audio
        assert audio.SPEECH_RATE_WPM < 200


class TestLogAttribution:

    def test_budget_warning_names_frame_and_backend(self):
        """UX-04: a latency line with no frame and no backend cannot be acted on."""
        import inspect
        import main
        src = inspect.getsource(main.ConnectionManager._process_video_frame_inner)
        assert "backend={self.vision_backend_name}" in src
        assert "frame #{self._frame_index}" in src

    def test_every_backend_branch_sets_a_name(self):
        import inspect
        import main
        src = inspect.getsource(main.ConnectionManager.__init__)
        for name in ("cpp-cpu", "gpu-cuda", "mock-blind"):
            assert name in src, f"backend {name} is not reported in logs"

    def test_intrinsics_actually_reach_the_detector(self):
        """Behavioural, not a source grep.

        The source-inspection test above passed while `poll_phone_streams` called
        `source.intrinsics()` on what is a @property — a TypeError that took out the whole frame
        path and surfaced only as "PIPELINE FAULT: TypeError". Grepping source proves a line
        exists, not that it runs. This exercises the wiring.
        """
        import main
        from vision_source import CameraIntrinsics

        real = CameraIntrinsics(fx=450.76, fy=450.33, cx=319.19, cy=240.71,
                                width=640, height=480, derived=False, source="test")

        class _StubSource:
            name = "phone_bridge"
            intrinsics = real                      # a property on the real class, a value here
            def poll_streams(self):
                return 0
            def gps_telemetry(self):
                return None

        class _StubDetector:
            def __init__(self):
                self.got = None
                self._frame_w, self._frame_h = 640, 480
            def set_intrinsics(self, fx, fy, cx, frame_width):
                self.got = (fx, fy, cx, frame_width)

        mgr = main.manager
        stub_det = _StubDetector()
        real_vision, real_source_fn = mgr.c_vision, mgr.phone_source
        try:
            mgr.c_vision = stub_det
            mgr.phone_source = lambda: _StubSource()
            mgr.poll_phone_streams()
        finally:
            mgr.c_vision, mgr.phone_source = real_vision, real_source_fn

        assert stub_det.got is not None, "intrinsics never reached the detector"
        assert stub_det.got == (450.76, 450.33, 319.19, 640)

    def test_missing_intrinsics_is_not_an_error(self):
        """A webcam, or a phone whose header had no usable intrinsics, must not fault the frame."""
        import main

        class _NoIntr:
            name = "phone_bridge"
            intrinsics = None
            def poll_streams(self):
                return 0
            def gps_telemetry(self):
                return None

        mgr = main.manager
        real_source_fn = mgr.phone_source
        try:
            mgr.phone_source = lambda: _NoIntr()
            mgr.poll_phone_streams()          # must not raise
        finally:
            mgr.phone_source = real_source_fn


# =================================================================================================
# DEPTH-02 / UX-06..07 — depth obstacles, box overlay, speech floor
# =================================================================================================

class TestDepthObstacles:

    def _flat(self, value=2.0, size=64):
        return np.full((size, size), value, dtype=np.float32)

    def _estimator(self):
        from model_paths import DEPTH_MODEL
        if not os.path.exists(DEPTH_MODEL):
            pytest.skip("depth model not downloaded")
        from depth_estimator import DepthEstimator
        return DepthEstimator(DEPTH_MODEL)

    def test_uniform_scene_reports_no_obstacle(self):
        """The percentile selector alone ALWAYS picks the nearest 15%, so without an absolute
        gate this reported an obstacle in 1108 of 1107 real frames. A flat scene must be silent."""
        est = self._estimator()
        assert est.find_obstacles(self._flat(), 640, 480) == []

    def test_a_genuinely_near_blob_is_reported(self):
        est = self._estimator()
        disp = self._flat(1.0)
        # A solid near patch inside the walking corridor (centre, lower half).
        disp[30:42, 24:36] = 6.0
        found = est.find_obstacles(disp, 640, 480)
        assert found, "a strongly-near region in the corridor must be reported"
        assert found[0]["label"] == "obstacle"
        assert found[0]["source"] == "depth"

    def test_uncalibrated_obstacle_refuses_to_invent_metres(self):
        """The model is affine-invariant. Without a scale reference there is no distance, and the
        honesty pattern says say so rather than emit a plausible number."""
        est = self._estimator()
        est.scale_k = None
        disp = self._flat(1.0)
        disp[30:42, 24:36] = 6.0
        found = est.find_obstacles(disp, 640, 480)
        assert found
        assert found[0]["depth_m"] is None
        assert found[0]["depth_is_relative"] is True

    def test_calibration_only_trusts_real_intrinsics(self):
        """Calibrating off a distance that was itself derived from a guessed focal length would
        launder a guess into something that looks measured."""
        est = self._estimator()
        est.scale_k = None
        disp = self._flat(2.0)
        guessed = [{"x": 100, "y": 100, "width": 200, "height": 200, "depth_m": 3.0,
                    "depth_from_real_intrinsics": False}]
        assert est.calibrate(disp, guessed, 640, 480) is False
        assert est.scale_k is None

        real = [dict(guessed[0], depth_from_real_intrinsics=True)]
        assert est.calibrate(disp, real, 640, 480) is True
        assert est.scale_k == pytest.approx(6.0)      # Z * disparity = 3.0 * 2.0

    def test_obstacle_overlapping_a_named_detection_is_suppressed(self):
        """No need to narrate 'obstacle' on top of 'person'."""
        est = self._estimator()
        disp = self._flat(1.0)
        disp[30:42, 24:36] = 6.0
        alone = est.find_obstacles(disp, 640, 480)
        assert alone
        covering = [{"x": 0, "y": 0, "width": 640, "height": 480}]
        assert est.find_obstacles(disp, 640, 480, existing=covering) == []


class TestBoxOverlay:

    def test_detector_draws_into_the_returned_frame(self):
        """UX-06: the dashboard renders `blurred_bytes`. Returning the input untouched — which is
        what both this module and the C++ core used to do — is why no box ever appeared."""
        from gpu_detector import GpuVisionEngine, draw_detections
        from model_paths import YOLO_ONNX
        if not os.path.exists(YOLO_ONNX):
            pytest.skip("yolo11s.onnx not downloaded")
        import cv2
        canvas = np.zeros((480, 640, 3), np.uint8)
        before = int((canvas > 0).sum())
        draw_detections(canvas, [{"x": 10, "y": 10, "width": 100, "height": 100,
                                  "label": "person", "confidence": 0.9, "depth_m": 1.5,
                                  "hazard_level": 3, "depth_from_real_intrinsics": True}])
        assert int((canvas > 0).sum()) > before

    def test_viewer_and_orchestrator_share_one_colour_table(self):
        """Duplicated tables are one edit away from the viewer and the dashboard disagreeing
        about what a colour means — the exact confusion the viewer exists to remove."""
        import importlib.util
        import gpu_detector
        path = os.path.join(os.path.dirname(__file__), "..", "..", "tools", "detection_viewer.py")
        if not os.path.exists(path):
            pytest.skip("viewer not present")
        spec = importlib.util.spec_from_file_location("dv", path)
        dv = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dv)
        assert dv.HAZARD_COLOURS is gpu_detector.HAZARD_COLOURS
        assert dv.draw_detections is gpu_detector.draw_detections


class TestRoutineSpeechFloor:

    def test_routine_speech_has_a_minimum_gap(self):
        """UX-07: removing the periodic reconfirm was not enough — the routine text flickers as
        detections jitter, and every flicker read as new information."""
        import inspect
        import main
        assert main.ROUTINE_MIN_GAP_S >= 1.0
        src = inspect.getsource(main.ConnectionManager._process_video_frame_inner)
        body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
        assert "routine_too_soon" in body
        assert "urgency < 3" in body, "the floor must not apply to hazards"


# =================================================================================================
# CFG-01 — a malformed .env must not stop the system starting
# =================================================================================================

class TestEnvConfigTolerance:
    """The orchestrator died at `from main import app` because `ROUTINE_RECONFIRM_S=0  # comment`
    parsed as a string. A tunable is not worth a crash in a safety system."""

    def _clean(self, name):
        os.environ.pop(name, None)

    def test_inline_comment_is_stripped(self):
        from env_config import env_float, env_int, env_bool
        os.environ["_T_F"] = '0      # 0 = never repeat routine "all clear"'
        os.environ["_T_I"] = "6   # floor between utterances"
        os.environ["_T_B"] = "1  # draw boxes"
        try:
            assert env_float("_T_F", 9.0) == 0.0
            assert env_int("_T_I", 9) == 6
            assert env_bool("_T_B", False) is True
        finally:
            for k in ("_T_F", "_T_I", "_T_B"):
                self._clean(k)

    def test_blank_value_means_use_the_default(self):
        """`LLAMA_THREADS=` is how a .env says 'you decide'; int('') would raise."""
        from env_config import env_int, env_float
        os.environ["_T_BLANK"] = ""
        try:
            assert env_int("_T_BLANK", 3) == 3
            assert env_float("_T_BLANK", 1.5) == 1.5
        finally:
            self._clean("_T_BLANK")

    def test_garbage_falls_back_loudly_instead_of_raising(self, capsys):
        from env_config import env_float
        os.environ["_T_JUNK"] = "not-a-number"
        try:
            assert env_float("_T_JUNK", 1.35) == 1.35
            assert "_T_JUNK" in capsys.readouterr().out
        finally:
            self._clean("_T_JUNK")

    def test_quoted_values_work(self):
        from env_config import env_float, env_str
        os.environ["_T_Q"] = '"2.5"'
        try:
            assert env_float("_T_Q", 0.0) == 2.5
            assert env_str("_T_Q", "x") == "2.5"
        finally:
            self._clean("_T_Q")

    def test_no_tunable_still_uses_bare_float_on_environ(self):
        """A grep-level guard: reintroducing `float(os.environ.get(...))` for these settings
        reintroduces the import-time crash."""
        import io as _io
        for fn in ("main.py", "gpu_detector.py", "depth_estimator.py", "audio.py", "agents.py"):
            path = os.path.join(os.path.dirname(__file__), "..", fn)
            src = _io.open(path, encoding="utf-8").read()
            for bad in ('float(os.environ.get(', 'int(os.environ.get('):
                assert bad not in src, f"{fn} parses an env var without env_config ({bad})"

    def test_shipped_env_files_have_no_inline_comments(self):
        """python-dotenv keeps everything after '=' verbatim. env_config now survives it, but the
        files themselves should still follow the convention the rest of this repo uses."""
        import io as _io
        import re as _re
        root = os.path.join(os.path.dirname(__file__), "..", "..", "..")
        for name in (".env", ".env.example"):
            path = os.path.join(root, name)
            if not os.path.exists(path):
                continue
            for line in _io.open(path, encoding="utf-8"):
                m = _re.match(r"^([A-Z_][A-Z0-9_]*)=(.*)$", line)
                if m and "#" in m.group(2):
                    raise AssertionError(
                        f"{name}: {m.group(1)} has an inline comment; put it on its own line")


# =================================================================================================
# ADMIN-01 — the admin panel and the location payload it consumes
# =================================================================================================

class TestAdminPanel:

    def _caregiver_dir(self):
        return os.path.join(os.path.dirname(__file__), "..", "..", "..", "apps", "caregiver")

    def test_panel_files_exist(self):
        for name in ("pubspec.yaml", os.path.join("lib", "main.dart"), os.path.join("lib", "telemetry.dart")):
            assert os.path.exists(os.path.join(self._caregiver_dir(), name)), f"missing {name}"

    def test_panel_is_mounted_and_reachable(self):
        import main
        routes = [getattr(r, "path", "") for r in main.app.routes]
        assert any(p.startswith("/admin") for p in routes), \
            "the admin panel is no longer mounted; a phone on the LAN has nothing to open"

    def test_full_gps_fix_is_forwarded_not_just_lat_lon(self):
        """A map drawn from a bare coordinate pair cannot show accuracy or fix age, and renders a
        3-5 m consumer fix as a precise dot."""
        import inspect
        import main
        src = inspect.getsource(main.rust_heartbeat_loop)
        body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
        assert 'telemetry_packet["gps"]' in body

    def test_flat_lat_lon_kept_for_the_governance_tier(self):
        """rust_governance reads json.get("latitude")/("longitude") (main.rs:303). Moving those
        under a nested key would silently blind the SOS dispatch path."""
        import inspect
        import main
        src = inspect.getsource(main.rust_heartbeat_loop)
        body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
        assert 'telemetry_packet["latitude"]' in body
        assert 'telemetry_packet["longitude"]' in body

    def test_gps_telemetry_omits_unreported_fields(self):
        """`absent means not reported` — a bearing of 0.0 is a claim of due north the phone never
        made. The panel renders absent as 'n/r' and must be able to tell the difference."""
        import vision_source
        src = vision_source.PhoneBridgeSource()
        src.last_gps = {"timestamp_ns": 1, "latitude": 20.25, "longitude": 85.8,
                        "accuracy_m": 100.0, "bearing_deg": None, "speed_mps": float("nan")}
        out = src.gps_telemetry()
        assert out["latitude"] == 20.25
        assert out["accuracy_m"] == 100.0
        assert "bearing_deg" not in out, "None must be omitted, not zeroed"
        assert "speed_mps" not in out, "NaN must be omitted, not zeroed"
        assert out["is_rtk_fixed"] is False
        assert out["fix_type"] == "phone GNSS"

    def test_panel_reads_fields_the_backend_actually_sends(self):
        """Pins the contract across the language boundary: every field Caregiver's Fix.fromTelemetry
        reads off `gps` must be one gps_telemetry() can emit."""
        import io as _io
        dart = _io.open(
            os.path.join(self._caregiver_dir(), "lib", "telemetry.dart"), encoding="utf-8"
        ).read()
        for field in ("latitude", "longitude", "accuracy_m", "bearing_deg", "speed_mps",
                      "fix_type"):
            assert field in dart, f"caregiver telemetry.dart never reads {field}"
        # And the fallback for a payload without nested gps block.
        assert "data['latitude']" in dart, "caregiver must still work against flat-only payload"
