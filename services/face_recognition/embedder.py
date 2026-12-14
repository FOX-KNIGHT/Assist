"""Face detection + embedding.

Wraps InsightFace buffalo_s, which bundles SCRFD detection with a
MobileFaceNet recogniser (w600k_mbf.onnx) -- the same architecture family
you will deploy on Android, so scores here transfer reasonably.

Embeddings are L2-normalised HERE, at the only place that produces them, so
cosine similarity downstream is just a dot product.

FACE-03 -- this is the fix for "everyone is recognised as Ayush".
InsightFace's `Face` object exposes TWO embeddings and they are not
interchangeable:

    f.embedding         raw, L2 norm ~= 25   (what this file used to return)
    f.normed_embedding  raw / ||raw||, norm 1.0

`gallery.py` compares with a bare dot product against a threshold of 0.6074,
a number that only means anything for UNIT vectors. Fed raw ones, the same
dot product came out around ||a||*||b||*cos = 619*cos, so the effective
cosine threshold became 0.6074/619 = 0.00098 -- i.e. essentially "is the
similarity not negative". Every face in the gallery matched every face in
front of the camera, the first (and only) enrolled person won every argmax,
and nothing was ever "unknown", so the registration dialogue could never
fire either. Both reported symptoms, one line of cause.

Source: R3Nexe/face_recognition_SIH (adapted for BlindAssistant sidecar)
"""

import numpy as np
from insightface.app import FaceAnalysis


class Embedder:
    def __init__(self, model: str = "buffalo_s", det_size: int = 640):
        # CPUExecutionProvider only — keeps this service hardware-agnostic.
        # First instantiation downloads buffalo_s (~125 MB) to ~/.insightface/models/.
        self.app = FaceAnalysis(name=model, providers=["CPUExecutionProvider"])
        self.app.prepare(ctx_id=-1, det_size=(det_size, det_size))

    def embed(self, bgr_image: np.ndarray) -> list[tuple[np.ndarray, np.ndarray, float]]:
        """Return a list of (embedding, bbox, det_score) for every face found.

        Sorted largest-face-first: on a head-mounted camera the person being
        addressed is usually the biggest face.  For a static/dashboard camera
        pick by bbox proximity to a YOLO person track instead.

        Returns:
            List of (embedding [512-d float32, L2-NORMALISED], bbox [x1,y1,x2,y2 int],
            det_score float). Empty list if no face is detected.
        """
        faces = self.app.get(bgr_image)
        if not faces:
            return []
        # Sort by bbox area descending (largest face first)
        faces = sorted(
            faces,
            key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]),
            reverse=True,
        )
        # normed_embedding, never embedding -- see the FACE-03 note above. It is a
        # property computed as embedding / l2norm(embedding), so this is the same
        # direction, at the scale the gallery's threshold is expressed in.
        return [
            (f.normed_embedding, f.bbox.astype(int), float(f.det_score))
            for f in faces
        ]

    def embed_one(self, bgr_image: np.ndarray) -> np.ndarray | None:
        """Return the embedding of the largest face only, or None.

        Use this for enrollment: single-face-in-frame is assumed.
        """
        results = self.embed(bgr_image)
        return results[0][0] if results else None
