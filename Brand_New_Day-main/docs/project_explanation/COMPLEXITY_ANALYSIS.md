# Time complexity of every model and algorithm

Derived by reading the implementations, not from textbook defaults. File and line references are
real. Compiled **2026-09-02**.

---

## Symbols

| | meaning | typical value here |
|---|---|---|
| `P` | pixels per frame | 640 × 480 = **307,200** |
| `A` | YOLO anchor rows | **3,549** (52²+26²+13² at 416 input) |
| `C` | COCO classes | **80** |
| `K` | boxes surviving the confidence gate | typically **< 50** |
| `D` | detections this frame | **0–20** |
| `T` | active tracks | **0–20** |
| `B` | connected components in the depth corridor | **0–10** |
| `N` | face embeddings in the gallery | **1–300** (20–60 people × ≤5) |
| `d` | embedding dimension | **512** |
| `V`,`E` | routing graph nodes / edges | tens |
| `Q` | speech queue length | **≈ 1** by construction |
| `n` | audio FFT window | **1,024** |
| `W` | words in a transcript | **< 20** |
| `L` | characters in a word | **< 15** |

---

## The headline

**Almost the entire per-frame path is `O(1)` in scene complexity.** A frame containing thirty
objects costs essentially the same as a frame containing none, because the two dominant stages —
YOLO and Depth Anything — are fixed-size tensor evaluations. Everything that *does* scale with
scene content (`D`, `T`, `B`, `K`) is bounded by small numbers and contributes microseconds.

That is a design property worth stating explicitly for a real-time safety system: **the worst case
equals the average case**, so a busy street cannot produce a latency spike that a quiet corridor
would not.

**There is exactly one place where that rule was broken, and it is the single worst defect in the
project's history.** See §3.

---

## 1. Per-frame perception

| Stage | Complexity | Where | Measured P50 |
|---|---|---|---|
| JPEG decode | `O(P)` | `cv2.imdecode` | 1.79 ms |
| Letterbox + blob | `O(P)` | `gpu_detector.py:420` | — |
| **YOLO11s forward** | **`O(1)`** — fixed 416×416 tensor | `gpu_detector.py`, ONNX Runtime CUDA | **11.87 ms** |
| YOLO decode | `O(A·C)` = 3,549 × 80, vectorised | `gpu_detector.py:426-437` | — |
| Confidence filter | `O(A)` | `gpu_detector.py:435` | — |
| **NMS** | **`O(K²)` worst case** — greedy | `cv2.dnn.NMSBoxes`, `gpu_detector.py:448` | — |
| **Depth Anything V2** | **`O(1)`** — fixed 252×252 tensor | `depth_estimator.py:154` | **12.79 ms** |
| Corridor median / percentile | `O(P)` avg — introselect | `depth_estimator.py:224,229` | — |
| Connected components | `O(P)` | `depth_estimator.py:240` | — |
| Per-blob 90th percentile | `O(P_blob)`, summing to `O(P)` | `depth_estimator.py:255` | — |
| Pinhole distance | `O(D)` | `gpu_detector._measure` | — |
| **process_frame_total** | **`O(P)` + two constant model evaluations** | | **28.69 ms** |

**The constant factors dominate by three orders of magnitude.** The `O(K²)` NMS with K < 50 is
~2,500 float comparisons — microseconds against 11.87 ms of inference. Asymptotic analysis is
genuinely the wrong lens for this pipeline; the measured P50/P95/P99 in
`SYSTEM_ARCHITECTURE.md` §3 is the real answer, and that is why the project gates on measurement
rather than on complexity.

### Why YOLO is `O(1)` and not `O(objects)`

The network evaluates a fixed computation graph on a fixed-size tensor. It always produces exactly
3,549 anchor predictions regardless of what is in front of the camera. Only the *post*-processing
(NMS, tracking) sees the object count, and those are the cheap parts.

---

## 2. Tracking

Two implementations, deliberately different.

### Python — greedy IoU (`gpu_detector._associate`, line 476)

```
for each detection d in D:          # O(D)
    for each track t in T:          # O(T)
        IoU(d, t)                   # O(1)
```

**`O(D · T)`** — with D, T ≤ 20 that is ≤ 400 IoU computations, sub-microsecond. Greedy, first-best
wins. It is not a Kalman filter; its only job is *stable track ids across frames*, because
`main.py` keys epistemic uncertainty and forward-predicts depth off them.

### C++ — sorted-greedy with a full cost matrix (`KalmanTracker.cpp:114-172`)

```
build T×D IoU cost matrix           O(T·D)
sort candidate matches by IoU       O(T·D · log(T·D))
walk in order, claim greedily       O(T·D)
```

**`O(T · D · log(T · D))`**, dominated by the sort.

Worth being precise for a judge: this is **not** the Hungarian algorithm. Hungarian gives the
globally optimal assignment at `O(n³)`; sorted-greedy is cheaper and near-optimal for the small,
well-separated box sets seen here. The code comments it as "Deep-SORT logic" because of the
appearance-distance tie-break, not because it implements Deep-SORT's full matching cascade.

### Kalman predict/update

**`O(1)` per track, `O(T)` per frame.** The state is fixed at 7 dimensions, so the matrix
operations are 7×7 — technically `O(k³)` = 343 operations, constant in every input that varies.

---

## 3. The one algorithm that is not `O(1)` in scene content — and it cost the project

**MOG2 foveated inference** (`HybridVisionEngine::DetectFrame`, `HybridVisionEngine.cpp:395-419`):

```
MOG2 background subtraction         O(P)
findContours over the mask          O(P)
for each contour:                   O(Ctr)
    RunYoloOnRegion(...)            ← A FULL 416×416 YOLO FORWARD, EACH
```

**`O(P + Ctr · YOLO)`.**

The idea was sound — run the expensive model only where something moved. It holds for a **fixed**
camera, where MOG2 learns the background and yields almost no contours; the core benchmarks at
~19 fps that way.

**On a head-mounted camera every pixel is apparent motion.** `Ctr` explodes, and the frame pays
*N* CPU YOLO forwards instead of one. Measured live:

| path | fps | frame age P95 |
|---|---|---|
| C++ MOG2 foveation, handheld | **1.4 – 5.8** | **10.0 – 17.0 s** |
| GPU whole-frame, handheld | **26.4 – 29.4** | **107 – 131 ms** |

The user was **7 to 17 seconds behind reality**.

The lesson generalises past this codebase: **an optimisation whose cost depends on input structure
must be benchmarked on the input structure it will actually see.** A static test image made this
algorithm look like a win, which is why the project's own notes now say: *never benchmark this
vision core on a still image or a looped frame.*

The GPU path is immune by construction — one whole-frame inference regardless of how much of the
scene is moving. It trades a genuinely better asymptotic profile for the loss of MOG2, HOG/Haar,
the Kalman filter and the occupancy grid, and that trade is recorded rather than hidden.

---

## 4. Face recognition

| Stage | Complexity | Where |
|---|---|---|
| SCRFD detection (`det_500m.onnx`) | **`O(1)`** — fixed 640×640 | `embedder.py` |
| Alignment + crop | `O(F)`, F = faces found | InsightFace |
| MobileFaceNet embed (`w600k_mbf.onnx`) | **`O(F)`** — one fixed 112×112 forward per face | `embedder.py` |
| L2 normalise | `O(d)` = 512 | `gallery._unit` |
| **Gallery match** | **`O(N · d)`** — brute-force dot product | `gallery.match_detail` |
| Best-per-person reduction | `O(N)` | `gallery.match_detail` |
| Rank candidates | `O(U log U)`, U = unique people | `gallery.match_detail` |
| Matrix rebuild (on change only) | `O(N · d)` | `gallery._rebuild_matrix` |

**Brute force is the correct choice here and the code says why.** At N ≤ 300, a single
`(N, 512) @ (512,)` BLAS matrix-vector product is a few microseconds. An ANN index (FAISS, HNSW)
would add build time, memory, a dependency and approximation error to beat a computation that is
already negligible — and approximate nearest neighbour on a *safety-adjacent identity* decision
would trade correctness for speed the system does not need.

**A complexity note that matters more than the complexity.** The bug that made every person
register as the same identity was not asymptotic at all — it was a **scale** error. Both operands
of the dot product must be unit length for the result to be a cosine similarity; raw InsightFace
embeddings have ‖v‖ ≈ 25, which multiplied every score by ≈619 and moved the effective threshold
from 0.6074 to 0.00098. Same `O(N·d)` before and after. **Complexity analysis would never have
found it**, which is a fair thing to say out loud when someone asks about algorithmic rigour.

---

## 5. Speech and safety arbitration

| Operation | Complexity | Where |
|---|---|---|
| `SpeechEvent.age` / `expired` | `O(1)` | `speech_arbiter.py:93` |
| **`Arbiter.superseded`** | **`O(1)`** — two integer/string comparisons | `speech_arbiter.py:156` |
| `Arbiter.admit` | `O(1)` — dict update | `speech_arbiter.py:150` |
| `Arbiter.drop_for` | `O(Q)` | `speech_arbiter.py:218` |
| `speech_composer.compose` | `O(D log D)` sort | `speech_composer.py:162` |
| `assert_speakable` | `O(len(text))` | `speech_composer.py` |

**`Q ≈ 1` is guaranteed, not hoped for.** The single-slot navigation rule means a new routine
observation replaces any queued one, so a backlog cannot form. The whole arbiter is effectively
constant-time — which matters, because it sits between the decision and the speaker and any cost
there is added directly to how stale the utterance is.

`compose` sorts to find the worst hazard and then uses **only the first element** (one obstacle per
utterance). A linear `max()` would be `O(D)`, but at D ≤ 20 the sort is clearer and free.

---

## 6. Audio

| Operation | Complexity | Where |
|---|---|---|
| RMS / VAD | `O(n)` | `mic_listener.py` |
| **FFT (`scipy.fft.rfft`)** | **`O(n log n)`**, n = 1024 | `audio.py:667` |
| Band argmax / median | `O(n)` | `audio.py:189,195` |
| Autocorrelation peak | `O(n)` | `audio.py:266` |
| Spectral centroid / ZCR (librosa) | `O(n log n)` | `audio.py:373-376` |
| **Wake-word match** | **`O(|phrases| · W · L²)`** | `wake_word.py:78-85` |
| TTS synthesis | not algorithmic — `O(len(text))` wall-clock, ~1–3 s | `audio.py` |

The wake-word `L²` term is `difflib.SequenceMatcher.ratio()`, which is quadratic in word length.
Per-word fuzzy matching is deliberate: cloud ASR mangles short phrases ("hey assistant" →
"hey assistance"), and exact matching fails often enough that a user would call the feature broken.
With phrases ≤ 3 words and L < 15 this is a few thousand character comparisons — irrelevant next to
the ASR call that precedes it.

---

## 7. Routing

`routing.py` uses **NetworkX**, not a hand-rolled search.

| Operation | Algorithm | Complexity |
|---|---|---|
| `nx.shortest_path(..., weight=…)` | Dijkstra (binary heap) | **`O(E + V log V)`** |
| `nx.shortest_simple_paths` | Yen's k-shortest-paths | **`O(K · V · (E + V log V))`** |
| Graph construction | — | `O(V + E)` |

At tens of nodes this is microseconds. Dijkstra rather than A* because there is no admissible
distance heuristic for an indoor semantic graph whose edge weights are *danger costs*, not metres —
a Euclidean heuristic would be inadmissible and could return a non-optimal (less safe) route.

---

## 8. Memory / RAG

| Operation | Complexity | Where | Measured |
|---|---|---|---|
| Sentence embedding | `O(1)` — fixed transformer | `rag.py` | **760.2 ms** CPU |
| Chroma similarity query | `O(N · d)` brute force | `rag.py` | — |
| **`_enforce_capacity`** | **`O(N)`** — pulls every doc *and embedding* | `rag.py:201-209` | **75.6 ms** at N=1000 |

This one is a real lesson in **amortisation beating asymptotics**. The complexity never changed —
what changed was how often the `O(N)` sweep ran. Evicting only the overflow meant that at
`count == limit + 1` exactly one row was deleted, so **every subsequent write paid the full sweep
again**. Evicting to 90% of the cap amortises the same `O(N)` work over ~100 writes.

Combined with an ungated per-frame call, this was measured taking the pipeline from 26 fps to 8 fps
with frame-age P95 jumping 114 ms → 1,693 ms. Same complexity class throughout.

---

## 9. Language models

| Model | Prompt (prefill) | Per generated token |
|---|---|---|
| Mistral-7B-Instruct Q4_K_M | `O(T² · d)` attention | `O(T · d)` with KV cache |
| LLaVA (+ mmproj) | `O(T² · d)` + `O(1)` vision encode | `O(T · d)` |
| Llama 3 (Ollama) | same | same |

**None of these are on the frame path, and the project's most instructive latency defects are all
about what happens when one accidentally is.** Three separate incidents, same shape:

- a **blocking** consensus vote — three sequential 7B generations, in the frame loop, no cadence gate;
- the same vote made asynchronous but submitted to the **detector's** thread pool, so it competed
  rather than blocked;
- a full generation dispatched **per frame** at 25 fps — perception inflated from ~20 ms to
  **6,629 ms**, frame age reached **75 s**.

The rule that came out of it is in `CLAUDE.md`: before adding any model call to the frame path,
gate it on all three — **a rate floor, an in-flight flag, and a dedicated executor.** The default
pool belongs to the detector.

---

## 10. Transport and governance

| Operation | Complexity |
|---|---|
| Protocol header parse (`<BQI`) | `O(1)` |
| Packet payload copy | `O(bytes)` |
| IMU batch decode | `O(samples)` — 21 B/sample |
| Frame drain-to-newest | `O(queued)`, then discard |
| Julia TTC / lethality | `O(1)` — closed-form |
| Julia `estimate_dynamic_mass` | `O(1)` — bbox volume × density |
| Rust heartbeat parse | `O(len(json))` |
| Rust `guardian_angel` poll | `O(1)` |
| `motion_state` variance | `O(window)` |
| Telemetry broadcast | `O(clients)` |

---

## 10b. The admin / assistant layer (added after this document was first written)

Four modules landed after the original pass. All four are **off the frame path by construction**,
and each has a test that fails if it ever grows a blocking import.

| Component | Complexity | Where | Note |
|---|---|---|---|
| `build_spatial_state` | **`O(D)`** | `spatial_state.py` | One dict comprehension over detections the tracker already produced. **Measured <1 ms for 40 objects** against a 28.9 ms frame budget |
| `object_from_detection` | `O(1)` | `spatial_state.py` | Fixed field count; one `atan2`, one `hypot` |
| `guidance.arbitrate` | **`O(D)`** | `guidance.py` | One scan for the worst blocker in the direction of travel |
| `GuidanceChannel.submit` | `O(1)` amortised | `guidance.py` | Set membership for the duplicate check; the outcome log is **bounded** (`history=20`), so it cannot grow |
| `parse_command` | `O(1)` | `guidance.py` | Fixed field validation, no parsing loop |
| `AssistantStateMachine` — every transition | **`O(1)`** | `assistant_state.py` | Two comparisons and a list append. `state` applies a timeout on read, still `O(1)` |
| `may_speak` / `holds_floor` | `O(1)` | `assistant_state.py` | Frozenset membership |
| Telemetry field merge (ADMIN-07) | **`O(K)`** | `admin_app/lib/telemetry.dart` | K = keys in the arriving message (~29). Runs on the app's UI isolate, never on the engine |
| `AerialScenePainter.paint` | **`O(N)`** | `admin_app/lib/spatial.dart` | N = objects drawn. Grid and corridor are `O(1)`. Runs on the **phone**, downstream of everything |

**The point worth making about all of these: they are the parts most likely to be assumed
expensive, and they are the cheapest in the system.** A 3D-looking operator view and a remote
command channel sound like they should cost something. They cost a linear pass over at most a few
dozen dicts, on a thread that was already building a telemetry payload — and the rendering happens
on a different device entirely.

That is a design property, not luck. `tests/test_spatial_state.py::TestItIsCheap` asserts the
measured per-call cost and that the module imports no I/O; `tests/test_guidance.py::
TestNothingBlocksPerception` asserts the same for arbitration. If either ever gains a socket, an
image copy or a sleep, those tests fail rather than the frame budget quietly slipping.

## 11. Summary table

| Component | Complexity | Scales with scene? |
|---|---|---|
| YOLO11s | `O(1)` | **No** |
| Depth Anything V2 | `O(1)` | **No** |
| SCRFD + MobileFaceNet | `O(F)` | Faces only |
| JPEG decode, corridor stats, connected components | `O(P)` | No — fixed resolution |
| YOLO decode | `O(A·C)` | No |
| NMS | `O(K²)` | Yes, bounded |
| Tracking (Python) | `O(D·T)` | Yes, bounded |
| Tracking (C++) | `O(T·D·log(T·D))` | Yes, bounded |
| **MOG2 foveation** | **`O(P + Ctr · YOLO)`** | **YES — unbounded. The defect** |
| Face gallery match | `O(N·d)` | No (gallery size) |
| Speech arbiter | `O(1)` / `O(Q≈1)` | No |
| Speech composer | `O(D log D)` | Yes, bounded |
| FFT / audio | `O(n log n)` | No |
| Wake word | `O(\|phrases\|·W·L²)` | No |
| Routing (Dijkstra) | `O(E + V log V)` | No |
| Routing (Yen's) | `O(K·V·(E+V log V))` | No |
| RAG embed | `O(1)` | No |
| RAG capacity sweep | `O(N)` amortised over ~100 writes | No |
| LLM prefill / decode | `O(T²·d)` / `O(T·d)` | **Off the frame path** |
| Spatial scene build | `O(D)` | Yes, bounded — <1 ms for 40 objects |
| Guidance arbitration | `O(D)` | Yes, bounded |
| Assistant state machine | `O(1)` | No |
| Admin telemetry merge | `O(K)` keys | No — runs on the phone |
| Aerial view paint | `O(N)` | On the phone, not the engine |

---

## 12. What this analysis is worth, honestly

Two things a judge should hear rather than a recited table:

**Complexity is not what governs this system's latency — constant factors are.** Two fixed-size
neural forwards account for 24.7 ms of a 28.7 ms budget. Every `O(D·T)`, `O(K²)` and `O(D log D)`
term in the pipeline together is well under a millisecond. That is why the project gates on a
measured P50/P95/P99 benchmark with a regression threshold, not on an asymptotic argument.

**But the one time complexity did govern latency, it was catastrophic and invisible to testing.**
The foveation path is `O(Ctr · YOLO)` where `Ctr` depends on camera motion. On a still image
`Ctr ≈ 0` and it benchmarks at 19 fps; on a walking user it collapsed to 1.4 fps and put the user
17 seconds behind reality. No unit test could see it, and a static-image benchmark actively
endorsed it.

The synthesis: **know the complexity so you know which inputs to benchmark on.** The asymptotics
told us `Ctr` was the variable that mattered; only measuring with a real moving camera told us how
large it gets.
