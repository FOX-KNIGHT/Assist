"""guidance.py — remote instructions from an operator, arbitrated by LOCAL safety.

ADMIN-06.

Why this file is shaped the way it is
-------------------------------------
`admin_app` was deliberately read-only. ADMIN-01 states the reason plainly: "It sends no commands,
so a mistaken or compromised operator session cannot steer the person it is watching." Adding a
command channel removes that guarantee, so the guarantee has to be replaced by something stronger
than a promise — which is what this module is.

**The operator does not command the user. The operator makes a REQUEST, and local perception
decides whether the user hears it.** That inversion is the whole design:

    admin -> validate -> LOCAL SAFETY ARBITRATION -> execute | modify | reject -> user

An operator on a laggy Wi-Fi link, looking at a video feed that is at best ~100 ms old, is a
worse judge of "is it safe to step right" than a depth model running on this frame. So a remote
instruction is never allowed to be the last word. If perception disagrees, perception wins and
the operator is told it was overridden.

Three rules that are not negotiable, each with a test
-----------------------------------------------------
1. **A command is structured, never free text.** Arbitrary remote strings reaching a text-to-speech
   engine pointed at a blind pedestrian is a remote-code-execution problem wearing a different
   hat. Only the verbs below exist, and each maps to a fixed sentence composed HERE.
2. **A command expires.** "Move forward" computed against a five-second-old scene is exactly the
   stale-guidance failure the whole speech arbiter exists to prevent, arriving by a different
   route.
3. **Local safety has final authority, always.** Not "usually", not "unless the operator forces
   it". There is no force flag, deliberately.

This module is pure logic: no sockets, no TTS, no clock of its own. Everything below is testable
without a phone, an operator, or a running orchestrator.
"""

from __future__ import annotations

import math as _math
import time as _time
import uuid as _uuid

# ---------------------------------------------------------------------------
# The command vocabulary
# ---------------------------------------------------------------------------

TURN_LEFT = "TURN_LEFT"
TURN_RIGHT = "TURN_RIGHT"
MOVE_FORWARD = "MOVE_FORWARD"
STOP = "STOP"
WAYPOINT = "WAYPOINT"
CANCEL = "CANCEL"

COMMAND_TYPES = frozenset({TURN_LEFT, TURN_RIGHT, MOVE_FORWARD, STOP, WAYPOINT, CANCEL})

# What the user actually hears. Composed here, from a fixed table, so no operator-supplied text
# can ever reach the speech engine.
_SPOKEN = {
    TURN_LEFT: "Your guide says turn left.",
    TURN_RIGHT: "Your guide says turn right.",
    MOVE_FORWARD: "Your guide says continue forward.",
    STOP: "Your guide says stop.",
    WAYPOINT: "Your guide has set a new destination.",
    CANCEL: "Your guide has cancelled that instruction.",
}

# Outcomes reported back to the operator.
ACCEPTED = "accepted"
REJECTED = "rejected"
EXPIRED = "expired"
SAFETY_OVERRIDE = "safety_override"
SUPERSEDED = "superseded"
DUPLICATE = "duplicate"

# How long a remote instruction stays meaningful. Short on purpose: see rule 2 above. The operator
# may shorten it per command, never lengthen it past this.
DEFAULT_TTL_S = 8.0
MAX_TTL_S = 20.0

# Hazard level at or above which local perception refuses a movement instruction outright. Matches
# the threat scale `evaluate_threat` produces, so this is the same notion of "critical" the local
# speech path already uses rather than a second opinion about danger.
CRITICAL_THREAT = 3

# A movement instruction is refused when something sits this close in the direction of travel,
# even below the critical threat level. Roughly a stride: inside it, a sidestep cannot clear.
BLOCKING_DISTANCE_M = 1.5


class GuidanceCommand:
    """One operator request. Immutable once constructed."""

    __slots__ = ("command_id", "session_id", "type", "direction_deg", "distance_m",
                 "issued_ts", "expires_ts", "operator")

    def __init__(self, *, command_id, session_id, type, direction_deg=None,
                 distance_m=None, issued_ts=None, ttl_s=DEFAULT_TTL_S, operator=None):
        self.command_id = command_id
        self.session_id = session_id
        self.type = type
        self.direction_deg = direction_deg
        self.distance_m = distance_m
        self.issued_ts = issued_ts if issued_ts is not None else _time.time()
        self.expires_ts = self.issued_ts + min(float(ttl_s or DEFAULT_TTL_S), MAX_TTL_S)
        self.operator = operator

    def expired(self, now: float) -> bool:
        return now >= self.expires_ts

    def to_dict(self) -> dict:
        return {
            "command_id": self.command_id, "session_id": self.session_id,
            "type": self.type, "direction_deg": self.direction_deg,
            "distance_m": self.distance_m, "issued_ts": self.issued_ts,
            "expires_ts": self.expires_ts, "operator": self.operator,
        }


def parse_command(payload: dict, *, session_id: str | None, now: float | None = None):
    """`(command, error)`. Exactly one is None.

    Rejects rather than coerces. A malformed remote instruction aimed at a blind pedestrian is not
    something to guess the intent of.
    """
    now = now if now is not None else _time.time()
    if not isinstance(payload, dict):
        return None, "payload must be an object"

    ctype = str(payload.get("type", "")).strip().upper()
    if ctype not in COMMAND_TYPES:
        return None, f"unknown command type {ctype!r}; expected one of {sorted(COMMAND_TYPES)}"

    # Session binding. Movement commands require a matching live session_id when known;
    # STOP and CANCEL always pass so emergency halting is never blocked.
    got_session = payload.get("session_id")
    if ctype not in (STOP, CANCEL) and session_id:
        if not got_session or got_session != session_id:
            return None, f"command session_id {got_session!r} does not match live session {session_id!r}"
    elif session_id and got_session and got_session != session_id:
        return None, f"command is for session {got_session!r}, live session is {session_id!r}"

    direction = payload.get("direction_deg")
    if direction is not None:
        try:
            direction = float(direction)
        except (TypeError, ValueError):
            return None, "direction_deg must be a number"
        if not _math.isfinite(direction) or not -180.0 <= direction <= 180.0:
            return None, "direction_deg must be within -180..180"

    distance = payload.get("distance_m")
    if distance is not None:
        try:
            distance = float(distance)
        except (TypeError, ValueError):
            return None, "distance_m must be a number"
        if not _math.isfinite(distance) or distance <= 0 or distance > 100:
            return None, "distance_m must be within 0..100"

    raw_ttl = payload.get("ttl_s", DEFAULT_TTL_S)
    if raw_ttl is None:
        return None, "ttl_s must be positive"
    try:
        ttl = float(raw_ttl)
    except (TypeError, ValueError):
        return None, "ttl_s must be a number"
    if not _math.isfinite(ttl) or ttl <= 0:
        return None, "ttl_s must be positive"

    return GuidanceCommand(
        command_id=str(payload.get("command_id") or _uuid.uuid4())[:36],
        session_id=got_session or session_id,
        type=ctype, direction_deg=direction, distance_m=distance,
        issued_ts=now, ttl_s=ttl, operator=payload.get("operator"),
    ), None


# ---------------------------------------------------------------------------
# Local safety arbitration
# ---------------------------------------------------------------------------

def _blocking_object(detections, side: str):
    """The worst object in the direction of travel, or None.

    `side` is 'left' | 'right' | 'ahead'. Uses `lateral_m` the same way `speech_composer._side_of`
    does, so the operator's view of "right" and the user's are the same thing.
    """
    worst = None
    for det in detections or []:
        lat = det.get("lateral_m")
        depth = det.get("depth_m")
        threat = int(det.get("hazard_level", 0) or 0)

        if side == "left":
            relevant = isinstance(lat, (int, float)) and lat < -0.1
        elif side == "right":
            relevant = isinstance(lat, (int, float)) and lat > 0.1
        else:
            relevant = (not isinstance(lat, (int, float))) or abs(lat) < 0.9
        if not relevant:
            continue

        near = isinstance(depth, (int, float)) and depth <= BLOCKING_DISTANCE_M
        if threat >= CRITICAL_THREAT or near:
            score = (threat, -(depth if isinstance(depth, (int, float)) else 1e6))
            if worst is None or score > worst[0]:
                worst = (score, det)
    return worst[1] if worst else None


_SIDE_FOR = {TURN_LEFT: "left", TURN_RIGHT: "right", MOVE_FORWARD: "ahead"}


def arbitrate(command: GuidanceCommand, detections, *, now: float,
              session_id: str | None = None) -> dict:
    """Decide what, if anything, the user hears. **Local perception has the final word.**

    Returns a dict with `outcome`, `speak` (the sentence or None) and `reason`.
    """
    if command.expired(now):
        return {"outcome": EXPIRED, "speak": None, "command_id": command.command_id,
                "reason": (f"command aged {now - command.issued_ts:.1f}s, past its "
                           f"{command.expires_ts - command.issued_ts:.1f}s life; a remote "
                           f"instruction about an old scene is the same failure as stale speech")}

    if session_id and command.session_id and command.session_id != session_id:
        return {"outcome": REJECTED, "speak": None, "command_id": command.command_id,
                "reason": "session no longer matches the live session"}

    # STOP and CANCEL are never refused. STOP can only ever reduce the user's exposure, and a
    # safety system that overrode "stop" because it disagreed would be indefensible.
    if command.type in (STOP, CANCEL):
        return {"outcome": ACCEPTED, "speak": _SPOKEN[command.type],
                "command_id": command.command_id, "reason": "always permitted"}

    side = _SIDE_FOR.get(command.type)
    if side:
        # Block remote movement instructions when local perception sees uncalibrated/relative-only depth.
        for det in detections or []:
            if det.get("depth_is_relative") and int(det.get("hazard_level", 0) or 0) >= 2:
                return {
                    "outcome": SAFETY_OVERRIDE,
                    "speak": "Stop.",
                    "command_id": command.command_id,
                    "reason": (f"local perception reports uncalibrated relative depth for "
                               f"{det.get('label', 'an obstacle')}; refusing remote movement"),
                    "blocked_by": {"label": det.get("label", "obstacle"),
                                   "depth_m": det.get("depth_m"),
                                   "hazard_level": det.get("hazard_level")},
                }
        blocker = _blocking_object(detections, side)
        if blocker is not None:
            label = blocker.get("label", "an obstacle")
            depth = blocker.get("depth_m")
            where = f" {depth:.1f} m away" if isinstance(depth, (int, float)) else ""
            # The user is told to STOP, not merely denied the operator's instruction. Silence
            # here would leave them walking into the thing perception just found.
            return {
                "outcome": SAFETY_OVERRIDE,
                "speak": "Stop.",
                "command_id": command.command_id,
                "reason": (f"local perception has {label}{where} to the {side} at threat level "
                           f"{blocker.get('hazard_level')}; the remote instruction was refused "
                           f"and the user was told to stop instead"),
                "blocked_by": {"label": label, "depth_m": depth,
                               "hazard_level": blocker.get("hazard_level")},
            }

    return {"outcome": ACCEPTED, "speak": _SPOKEN[command.type],
            "command_id": command.command_id, "reason": "no local conflict"}


class GuidanceChannel:
    """Holds the one currently-active instruction and the recent outcome log.

    One slot, not a queue: a backlog of remote instructions is the same failure as a backlog of
    speech, and the newest instruction is the only one an operator still means.
    """

    def __init__(self, history: int = 20, max_seen: int = 1000):
        from collections import OrderedDict
        self.active: GuidanceCommand | None = None
        self.log: list[dict] = []
        self._history = history
        self._max_seen = max_seen
        self._seen: "OrderedDict[str, None]" = OrderedDict()
        self.counters = {ACCEPTED: 0, REJECTED: 0, EXPIRED: 0,
                         SAFETY_OVERRIDE: 0, SUPERSEDED: 0, DUPLICATE: 0}

    def submit(self, command: GuidanceCommand, detections, *, now: float,
               session_id: str | None = None) -> dict:
        if command.command_id in self._seen:
            result = {"outcome": DUPLICATE, "speak": None,
                      "command_id": command.command_id,
                      "reason": "this command_id was already handled"}
            self._record(result)
            return result
        self._seen[command.command_id] = None
        while len(self._seen) > self._max_seen:
            self._seen.popitem(last=False)

        if self.active is not None and not self.active.expired(now):
            superseded = self.active.command_id
            self._record({"outcome": SUPERSEDED, "speak": None, "command_id": superseded,
                          "reason": f"replaced by {command.command_id}"})

        result = arbitrate(command, detections, now=now, session_id=session_id)
        if command.type in (CANCEL, STOP) and result["outcome"] == ACCEPTED:
            self.active = command if command.type == STOP else None
        elif result["outcome"] in (SAFETY_OVERRIDE, REJECTED, EXPIRED):
            self.active = None
        elif result["outcome"] == ACCEPTED:
            self.active = command
        self._record(result)
        return result

    def _record(self, result: dict) -> None:
        self.counters[result["outcome"]] = self.counters.get(result["outcome"], 0) + 1
        self.log.append(result)
        if len(self.log) > self._history:
            self.log.pop(0)

    def status(self, now: float) -> dict:
        active = None
        if self.active is not None and not self.active.expired(now):
            active = self.active.to_dict()
        return {"active": active, "counters": dict(self.counters),
                "recent": self.log[-5:]}
