"""speech_composer.py — what the user actually hears (SPEECH-01).

The problem this solves
-----------------------
`_process_video_frame_inner` built ONE string and used it for three different audiences: the
websocket reply, the dashboard telemetry, and the text handed to the text-to-speech engine. It
was shaped for the first two, so what reached the user's ear was a debug line:

    "  Appliances appear safe. MOVEMENT RIGHT. STOP. | [Julia Physics: TTC=1.3s, Lethality=0.42]
     | Drift 4.2 m | [DEFERRED - COGNITIVE LOAD 0.42]  Vision Detected: 3 hazards"

Every defect in that sentence is the same defect: it was assembled by appending diagnostics, so
the listener gets the system's internal state instead of an instruction. Rewriting the string
would not fix it, because the next diagnostic anyone appends to `action_decision` lands in the
user's ear again. The fix is structural — **speech is composed from the structured detections,
never from the accumulated debug string** — and that is what this module is.

The rule it implements
----------------------
    [Immediate safe direction] + [Object identification]

    "Move slightly right to avoid a chair"      not  "Chair, 1.2 meters, 50cm wide"
    "Stop. Person just ahead."                  not  "HALT. TTC=0.8s, lethality 0.91"

Why no numbers, at all
----------------------
Not a style preference. A distance in metres is a number the listener has to convert into a body
movement while walking, and they cannot verify it — monocular depth here is a heuristic from an
assumed object height (KinematicsEngine.cpp:19-33), routinely 15% out before DEPTH-01, and for
depth-model obstacles there is no metric scale at all. Speaking "1.2 metres" states a precision
the system does not have and asks the user to do arithmetic in traffic. A direction and a name
are both immediately actionable and honestly within what the sensors support.

`assert_speakable()` enforces it, and the tests hold the line: if a digit reaches this module's
output, something is leaking telemetry into the ear again.
"""

import math
import re

# Lateral offset bands, in metres, for turning a measurement into a word. The listener never
# hears these numbers — they only choose the adverb.
#
# 0.35 m is roughly a shoulder's width of clearance: inside that the obstacle is effectively in
# the path and a sidestep will not clear it, so the instruction becomes "stop" rather than a
# nudge. Beyond 0.9 m it is off to one side and worth no more than a mention.
_LATERAL_SIDESTEP_M = 0.35
_LATERAL_CLEAR_M = 0.90

# Depth bands, metres, for the same purpose. Only ever consulted when a distance is real —
# a depth-model obstacle carries `depth_is_relative` and gets no proximity word at all.
_DEPTH_IMMEDIATE_M = 1.5
_DEPTH_NEAR_M = 3.0

# Labels that read badly with a naive article, or that the Indic adapter (Feature 21) invents.
_ARTICLE_OVERRIDES = {
    "person": "a person",
    "pedestrian": "a person",
    "people": "people",
    "stray dog": "a stray dog",
    "cattle": "cattle",
    "two-wheeler": "a motorbike",
    "autorickshaw": "an auto",
    "obstacle": "something",          # the depth model cannot name it; do not pretend it can
}

_VOWELS = "aeiou"


def _with_article(label: str) -> str:
    """'chair' -> 'a chair'; 'obstacle' -> 'something'; 'umbrella' -> 'an umbrella'."""
    key = (label or "").strip().lower()
    if not key:
        return "something"
    if key in _ARTICLE_OVERRIDES:
        return _ARTICLE_OVERRIDES[key]
    return ("an " if key[0] in _VOWELS else "a ") + key


def _is_finite(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))


def _hazard_rank(det: dict) -> tuple:
    """Sort key: worst threat first, then nearest.

    Only ONE obstacle is ever narrated per utterance. Listing three is how a warning becomes
    noise the user learns to talk over, and by the time the third is spoken the first has moved.
    """
    depth = det.get("depth_m")
    # Unknown or non-finite distance sorts as far away rather than as zero.
    depth_key = float(depth) if _is_finite(depth) else 9e9
    return (-int(det.get("hazard_level", 0) or 0), depth_key)


def _side_of(det: dict) -> str:
    """'left', 'right' or 'ahead', from the lateral offset. Positive lateral_m is to the right
    (KinematicsEngine.cpp:36-37)."""
    lat = det.get("lateral_m")
    if not _is_finite(lat):
        return "ahead"
    if abs(lat) < _LATERAL_SIDESTEP_M:
        return "ahead"
    return "right" if lat > 0 else "left"


def _proximity_word(det: dict) -> str:
    """'just ahead' / 'ahead' / '' — and nothing at all when the distance is not metric.

    A depth-model obstacle has `depth_is_relative` set: it is genuinely close, but the system
    cannot say how close, so it gets a bare direction rather than a proximity claim it cannot
    support.
    """
    if det.get("depth_is_relative"):
        return ""
    depth = det.get("depth_m")
    if not _is_finite(depth):
        return ""
    if depth <= _DEPTH_IMMEDIATE_M:
        return "just ahead"
    if depth <= _DEPTH_NEAR_M:
        return "ahead"
    return ""


def _clearer_side(detections: list, subject: dict) -> str:
    """Which way to step when the obstacle is dead ahead.

    Picks the side with fewer other obstacles, so the instruction does not walk the user out of
    one hazard and into the next. A tie goes right — arbitrary, but *consistently* arbitrary is
    worth more here than a coin flip: a user learns what the system does when it has no
    preference, and an unpredictable assistant is one you stop trusting.
    """
    left = right = 0
    for det in detections:
        if det is subject:
            continue
        lat = det.get("lateral_m")
        if not _is_finite(lat):
            continue
        if lat < 0:
            left += 1
        elif lat > 0:
            right += 1
    if left < right:
        return "left"
    return "right"


def _urgency_of(det: dict) -> int:
    return int(det.get("hazard_level", 0) or 0)


def _hazard_phrase(hazards, adl_warning: str = "") -> str:
    """Distill non-YOLO hazard alerts (Overhang, Drop-off, ADL, wet surface) into a number-free cue."""
    if adl_warning and ("CRITICAL" in adl_warning or "WARNING" in adl_warning):
        if "stove" in adl_warning.lower() or "burner" in adl_warning.lower():
            return "Stop. Hot appliance ahead."
        return "Caution. Hazard nearby."
    for h in (hazards or ()):
        low = str(h).lower()
        if "drop-off" in low or "negative obstacle" in low or "stair" in low:
            return "Stop. Drop-off ahead."
        if "overhang" in low:
            return "Duck. Overhead hazard ahead."
        if "wet" in low or "slippery" in low or "puddle" in low:
            return "Caution. Slippery surface ahead."
    return ""


def compose(detections, *, halt: bool = False, reflex: str = "",
            hazards=None, adl_warning: str = "") -> str:
    """The sentence the user hears. Never contains a number.

    `halt` is set when a higher tier has already decided to stop the user (a critical physics
    verdict, a rejected safety consensus). `reflex` is the peripheral-vision override, which
    outranks everything because it fires before classification.
    """
    if reflex:
        return "Stop."

    ranked = sorted(
        [d for d in (detections or []) if isinstance(d, dict)],
        key=_hazard_rank,
    )

    non_yolo_cue = _hazard_phrase(hazards, adl_warning)

    if not ranked:
        if halt:
            return "Stop."
        if non_yolo_cue:
            return non_yolo_cue
        return "Path clear."

    subject = ranked[0]
    name = _with_article(str(subject.get("label", "")))
    side = _side_of(subject)
    near = _proximity_word(subject)

    if halt or _urgency_of(subject) >= 3:
        where = f" {near}" if near else (f" on the {side}" if side != "ahead" else "")
        return f"Stop. {name.capitalize()}{where}.".replace("  ", " ")

    if non_yolo_cue:
        return non_yolo_cue

    if side == "ahead":
        go = _clearer_side(ranked, subject)
        where = f" {near}" if near else ""
        return f"Move {go} to avoid {name}{where}."

    go = "left" if side == "right" else "right"
    lat = abs(subject.get("lateral_m", 0.0) or 0.0)
    adverb = "slightly " if lat < _LATERAL_CLEAR_M else ""
    return f"Move {adverb}{go} to avoid {name}."


_DIGIT = re.compile(r"\d")


def assert_speakable(text: str) -> str:
    """Guard: speech must carry no digits.

    Cheap, and it fails loudly at the one boundary that matters. Every regression this module
    exists to prevent — a new diagnostic appended upstream, a distance formatted into a warning,
    a percentage in a status line — shows up here as a digit in a sentence.
    """
    if _DIGIT.search(text or ""):
        raise ValueError(
            f"Spoken text must not contain numbers; telemetry is leaking into the ear: {text!r}"
        )
    return text
