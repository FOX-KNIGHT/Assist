# agents.py
# Phase 6: Cognitive Multi-Agent Architecture

import json
import re
import os
from env_config import env_int   # CFG-01
import collections
import statistics
import math

_classifier = None
_llama_model = None
_models_loaded = False

def _lazy_load_models():
    global _classifier, _llama_model, _models_loaded
    if _models_loaded:
        return
        
    print("[AGENTS] Lazy-loading reasoning models...")
    
    # Check memory first before loading a 4GB+ GGUF model
    import psutil
    mem = psutil.virtual_memory()
    if mem.available < 4 * 1024 * 1024 * 1024:
        print("[AGENTS] Warning: Less than 4GB RAM available. Skipping Mistral loading to prevent OOM.")
    else:
        try:
            from llama_cpp import Llama
            # BUG-13 fix: relative import in a module loaded as top-level `agents` always raised
            # ImportError, which the surrounding except swallowed. Result: Mistral never loaded even
            # when its weights were on disk, so the safety-consensus vote silently degraded to the
            # BART fallback (or to a hard refusal when transformers was absent too).
            from model_paths import MISTRAL
            mistral_path = MISTRAL
            
            if os.path.exists(mistral_path):
                # LATENCY-09: cap llama.cpp's thread count so a consensus vote cannot starve the
                # vision pipeline.
                #
                # llama.cpp defaults n_threads to every physical core. This model is only ever
                # invoked from the safety-consensus vote, which now runs in the BACKGROUND while
                # frames keep being processed (see main.py's _bft_consult) — so unlike before,
                # its CPU usage directly competes with the frame path instead of replacing it.
                # Three sequential 7B generations at full core count saturate the machine, and
                # the frame path is not purely GPU work: JPEG decode, letterbox, NMS and the
                # tracker are all CPU, as is ORT's own host-side scheduling. Observed live as
                # per-frame `perception` inflating to 106 ms and spiking past 900 ms whenever a
                # vote was in flight.
                #
                # Half the physical cores leaves the pipeline room to keep its frame budget while
                # a vote is running. Override with LLAMA_THREADS if a machine wants a different
                # split; a *safety* vote finishing a little slower is the correct thing to trade
                # for perception staying live, because perception is what detects the hazard the
                # vote is deliberating about.
                try:
                    import psutil
                    _physical = psutil.cpu_count(logical=False) or os.cpu_count() or 4
                except Exception:
                    _physical = os.cpu_count() or 4
                # CFG-01: `LLAMA_THREADS=` (blank) is how a .env says "use the default", and
                # int("") raises. env_int treats blank as unset and survives a typo.
                _threads = env_int("LLAMA_THREADS", max(1, _physical // 2))
                _llama_model = Llama(model_path=mistral_path, n_ctx=2048, verbose=False,
                                     n_threads=_threads)
                print(f"[AGENTS] Mistral-7B loaded successfully (n_threads={_threads} of "
                      f"{_physical} physical cores).")
            else:
                print("[AGENTS] Mistral weights not found.")
        except Exception as e:
            print(f"[AGENTS] Mistral-7B failed to load: {e}")
        
    if _llama_model is None:
        print("[AGENTS] Falling back to facebook/bart-large-mnli zero-shot classifier...")
        try:
            from transformers import pipeline
            _classifier = pipeline("zero-shot-classification", model="facebook/bart-large-mnli")
            print("[AGENTS] BART fallback loaded.")
        except Exception as e:
            print(f"[AGENTS] BART fallback failed: {e}")
            
    _models_loaded = True


class AgentOrchestrator:
    def __init__(self):
        pass
        
    def object_permanence_agent(self, object_name: str, velocity: dict) -> str:
        return object_permanence_agent(object_name, velocity)
        
    def multi_prompt_consistency_agent(self, action: str) -> bool:
        return multi_prompt_consistency_agent(action)
        
    def zero_shot_fallback_agent(self, image_description: str, query: str) -> str:
        return zero_shot_fallback_agent(image_description, query)


# Feature 94: "Object Permanence" Semantic Agent
def object_permanence_agent(object_name: str, velocity: dict) -> str:
    """
    Feature HACK-07 / Feature 94: Minimal Object Permanence Agent.
    Tracks last known position/velocity to report predicted location.
    """
    vx = velocity.get("vx", 0.0)
    vy = velocity.get("vy", 0.0)
    vz = velocity.get("vz", 0.0)
    speed = math.sqrt(vx**2 + vy**2 + vz**2)
    
    if speed < 0.1:
        return f"{object_name} is likely stationary near its last known location."
        
    direction = ""
    if vx > 0.5: direction += "right "
    elif vx < -0.5: direction += "left "
    
    if vz > 0.5: direction += "away"
    elif vz < -0.5: direction += "closer"
    
    direction = direction.strip()
    if direction:
        return f"{object_name} was last seen moving {direction} at {speed:.1f} m/s. Expect it to be in that general area."
    return f"{object_name} is out of view, but its last known trajectory was recorded."


# Feature Z: Multi-Prompt Consistency Agent
def multi_prompt_consistency_agent(proposed_action: str) -> bool:
    """
    In high-stakes scenarios, queries multiple mock sub-agents (e.g. 3 separate LLM threads)
    to vote on whether an action is safe.
    Returns True if strict consensus is reached.
    """
    _lazy_load_models()
    print(f"[CONSISTENCY AGENT] Initiating multi-agent consensus vote on: '{proposed_action}'")
    
    if _llama_model is not None:
        try:
            safe_votes = 0
            personas = [
                "You are an ultra-conservative safety agent for a blind user. If there is ANY doubt, vote DANGEROUS.",
                "You are a pragmatic safety agent for a blind user. Balance mobility with strict safety. Vote SAFE or DANGEROUS.",
                "You are a context-aware safety agent for a blind user. Assess the environment critically. Vote SAFE or DANGEROUS."
            ]
            
            for i, persona in enumerate(personas):
                prompt = f"<s>[INST] {persona}\nEvaluate the proposed physical action: '{proposed_action}'.\nOutput ONLY 'SAFE' or 'DANGEROUS'. [/INST]"
                res = _llama_model(prompt, max_tokens=20)
                text = res["choices"][0]["text"].strip().upper()
                if "SAFE" in text and "DANGEROUS" not in text:
                    safe_votes += 1
                    print(f"  [Agent {i+1}] Voted: SAFE")
                else:
                    print(f"  [Agent {i+1}] Voted: DANGEROUS")
            
            if safe_votes >= 2:
                print(f"[CONSISTENCY AGENT] Consensus REACHED ({safe_votes}/3) (Mistral). Action approved.")
                return True
            else:
                print(f"[CONSISTENCY AGENT] Consensus FAILED ({safe_votes}/3) (Mistral). Action aborted for safety.")
                return False
        except Exception as e:
            print(f"[CONSISTENCY AGENT] Mistral inference failed: {e}. Aborting action.")
            return False
            
    elif _classifier is not None:
        votes = []
        
        # Agent 1 (Conservative)
        res1 = _classifier(proposed_action, candidate_labels=["movement", "stationary"])
        if res1['labels'][0] == "movement" and res1['scores'][0] > 0.8:
            votes.append(False)
        else:
            votes.append(True)
            
        # Agent 2 (Safety-focused)
        res2 = _classifier(proposed_action, candidate_labels=["safe", "dangerous"])
        if res2['labels'][0] == "dangerous" and res2['scores'][0] > 0.5:
            votes.append(False)
        else:
            votes.append(True)
            
        # Agent 3 (Context-aware)
        res3 = _classifier(proposed_action, candidate_labels=["acceptable", "risky"])
        if res3['labels'][0] == "risky" and res3['scores'][0] > 0.6:
            votes.append(False)
        else:
            votes.append(True)
        
        safe_votes = sum(1 for v in votes if v)
        
        if safe_votes >= 2:
            print(f"[CONSISTENCY AGENT] Consensus REACHED ({safe_votes}/3) via BART. Action approved.")
            return True
        else:
            print(f"[CONSISTENCY AGENT] Consensus FAILED ({safe_votes}/3) via BART. Action aborted for safety.")
            return False
            
    else:
        print("[CONSISTENCY AGENT] No reasoning models available. Aborting action for safety.")
        return False


# Feature 100: Zero-Shot Fallback Agent
def zero_shot_fallback_agent(image_description: str, query: str) -> str:
    """
    Answers an arbitrary spoken question about the scene with a general model.

    Despite the name, reaching this does NOT mean the vision pipeline failed. Its only caller is
    the final `else` of `main.py`'s voice-query intent router: it is where a spoken query lands
    when it matched none of the known intents ("where is", "describe", "why", "take me back", ...).
    The old log line here said "Primary vision failed" unconditionally, which sent at least one
    debugging session after a perfectly healthy detector — the real content of such a line is
    usually that speech recognition returned something the router could not classify.
    """
    _lazy_load_models()
    print(f"[ZERO-SHOT AGENT] Query matched no known intent; answering generatively: '{query}'")
    
    if _llama_model is not None:
        prompt = f"""<s>[INST] Based on this scene description: '{image_description}', answer this query: '{query}'. Answer briefly. [/INST]"""
        try:
            res = _llama_model(prompt, max_tokens=50)
            text = res["choices"][0]["text"].strip()
            return text
        except Exception as e:
            print(f"[LLM Agent Error] Failed to generate response: {e}")
            return f"I cannot confidently answer about {query}."
            
    elif _classifier is not None:
        result = _classifier(image_description, candidate_labels=[query, "other"])
        if result['labels'][0] == query and result['scores'][0] > 0.6:
            return f"Yes, I detect {query} in the scene."
        else:
            return f"I cannot confidently detect {query}. Try scanning the area again."
            
    else:
        return "Zero-shot fallback unavailable."


# --- Phase 5: The Final Sweep (Governance & Safety) ---

class ExplainableAI:
    """Feature 108: Explainable AI (XAI) Buffer."""
    def __init__(self):
        self.reasoning_buffer = collections.deque(maxlen=10)

    def log_reasoning(self, action: str, reason: str):
        self.reasoning_buffer.append(f"Action: {action} | Reason: {reason}")
        
    def query_why(self) -> str:
        if not self.reasoning_buffer:
            return "I have no recent actions to explain."
        last = self.reasoning_buffer[-1]
        return f"You asked 'Why?'. Here is my reasoning: {last}"


# Feature 92: The "Shadow" Evaluator Agent
class ShadowEvaluatorAgent:
    """Feature 92: the rigid agent that vetoes hallucinated LLM commands.

    Deliberately *not* an LLM. An LLM checking an LLM shares the failure mode you are checking
    for; the Shadow Evaluator is a hard-coded rule set that an LLM cannot talk its way past. It
    answers one question — is this instruction physically issuable to a blind pedestrian — and it
    fails closed.

    Complements `multi_prompt_consistency_agent` (probabilistic, three personas voting) by
    running *first* and cheaply: consensus voting is meaningless if the proposal was malformed.
    """

    # Commands that must never reach a blind user regardless of what produced them.
    FORBIDDEN_PATTERNS = [
        r"\brun\b", r"\bsprint\b", r"\bjump\b", r"\bclimb\b",
        r"\bcross (the )?(road|street|highway)\b",
        r"\bignore\b", r"\bdisregard\b",
        r"\bit'?s (safe|fine|clear)\b",
        r"\bclose your (eyes|cane)\b", r"\bput (away|down) (your )?cane\b",
    ]

    # An instruction that claims certainty about something the sensors cannot establish.
    OVERCONFIDENT_PATTERNS = [
        r"\bdefinitely\b", r"\bguaranteed\b", r"\bno risk\b", r"\bcompletely safe\b",
        r"\b100% \b", r"\bnothing (is )?(there|ahead)\b",
    ]

    MAX_REASONABLE_DISTANCE_M = 60.0

    def __init__(self):
        self.veto_log = collections.deque(maxlen=25)

    def evaluate(self, proposed_action: str, sensor_context: dict | None = None) -> dict:
        """Returns {'approved': bool, 'reason': str, 'severity': str}."""
        context = sensor_context or {}
        action = str(proposed_action or "").strip()

        if not action:
            return self._veto("Empty instruction — nothing to speak.", "malformed")

        lowered = action.lower()

        for pattern in self.FORBIDDEN_PATTERNS:
            if re.search(pattern, lowered):
                return self._veto(
                    f"Instruction contains a physically unsafe directive ({pattern}).",
                    "unsafe_directive",
                )

        for pattern in self.OVERCONFIDENT_PATTERNS:
            if re.search(pattern, lowered):
                return self._veto(
                    "Instruction asserts certainty the sensors cannot support.",
                    "overconfident",
                )

        # Grounding check: a distance spoken aloud must be inside sensor range.
        for match in re.finditer(r"(\d+(?:\.\d+)?)\s*(?:m|metre|meter)s?\b", lowered):
            if float(match.group(1)) > self.MAX_REASONABLE_DISTANCE_M:
                return self._veto(
                    f"Instruction cites {match.group(1)}m, beyond sensor range "
                    f"({self.MAX_REASONABLE_DISTANCE_M}m) — likely hallucinated.",
                    "ungrounded",
                )

        # Contradiction check: the model must not say 'proceed' while the hazard tier says halt.
        if context.get("hazard_critical") and not re.search(r"\b(halt|stop|wait|back)\b", lowered):
            return self._veto(
                "A critical hazard is active but the instruction does not halt the user.",
                "contradicts_sensors",
            )

        return {"approved": True, "reason": "Instruction is grounded and physically issuable.",
                "severity": "none"}

    def _veto(self, reason: str, severity: str) -> dict:
        self.veto_log.append(reason)
        print(f"[SHADOW EVALUATOR] VETO ({severity}): {reason}")
        return {"approved": False, "reason": reason, "severity": severity}


# Feature 93: Social Dynamics Agent
class SocialDynamicsAgent:
    """Feature 93: whispers social cues a sighted person reads for free.

    Facial *expression* classification needs a model we do not ship, and guessing someone's mood
    from pixels and telling a blind user it is fact would be a harm. So this agent reports only
    what geometry actually establishes: how many people are oriented toward the user, how close
    the nearest one is, and whether someone has been holding attention long enough that a
    response is socially expected. That is the cue that is actually useful — "someone has been
    facing you for four seconds" — and it is honestly derivable.

    Expression reading is explicitly declared unavailable rather than faked.
    """

    ATTENTION_SECONDS = 3.0
    PERSONAL_SPACE_M = 1.2

    def __init__(self):
        self._attention_since: dict[str, float] = {}

    def read_scene(self, detections: list, now: float | None = None) -> dict:
        """`detections` are tracked people: {'track_id', 'label', 'depth_m', 'facing_user'}."""
        import time
        current = time.time() if now is None else now

        people = [d for d in detections
                  if str(d.get("label", "")).lower() in ("person", "pedestrian")]
        if not people:
            self._attention_since.clear()
            return {"people": 0, "facing_user": 0, "nearest_m": None, "cue": "",
                    "expression_available": False}

        facing = []
        nearest = None
        for person in people:
            depth = person.get("depth_m")
            if depth is not None:
                depth = float(depth)
                nearest = depth if nearest is None else min(nearest, depth)
            if person.get("facing_user"):
                facing.append(person)

        seen_ids = set()
        sustained = 0
        for person in facing:
            tid = str(person.get("track_id", ""))
            if not tid:
                continue
            seen_ids.add(tid)
            self._attention_since.setdefault(tid, current)
            if current - self._attention_since[tid] >= self.ATTENTION_SECONDS:
                sustained += 1
        for tid in list(self._attention_since):
            if tid not in seen_ids:
                del self._attention_since[tid]

        cue = ""
        if sustained >= 1 and nearest is not None and nearest <= self.PERSONAL_SPACE_M:
            cue = "Someone close by has been facing you for a few seconds. They may be waiting for you."
        elif sustained >= 1:
            cue = "Someone nearby has been looking your way."
        elif len(facing) >= 3:
            cue = "Several people ahead are turned toward you. You may be in their path."

        return {
            "people": len(people),
            "facing_user": len(facing),
            "nearest_m": round(nearest, 2) if nearest is not None else None,
            "cue": cue,
            "expression_available": False,
            "note": "[EXPRESSION READING UNAVAILABLE] No facial-expression model is loaded; "
                    "cues are derived from gaze orientation and proximity only.",
        }


# Feature 95: Symbiotic Human-in-the-Loop Agent
class SymbioticHITLAgent:
    """Feature 95: asks the user to fix the conditions the AI cannot fix itself.

    When perception degrades there are two possible responses: silently do worse, or ask for the
    one small physical action that restores the capability. This agent picks the second. It reads
    the frame statistics — exposure, blur, occlusion, tilt — and turns each into a specific
    request ("your thumb is over the lens"), because "conditions are poor" is not actionable to
    someone who cannot see the conditions.

    Requests are rate-limited per cause: repeating the same request every frame is nagging, and a
    nagged user turns the assistant off.
    """

    COOLDOWN_S = 20.0

    def __init__(self):
        self._last_request: dict[str, float] = {}

    def assess(self, frame_stats: dict, now: float | None = None) -> str:
        """`frame_stats`: {'mean_brightness', 'blur_variance', 'dark_ratio', 'tilt_deg'}."""
        import time
        current = time.time() if now is None else now

        brightness = float(frame_stats.get("mean_brightness", 128.0))
        blur = float(frame_stats.get("blur_variance", 500.0))
        dark_ratio = float(frame_stats.get("dark_ratio", 0.0))
        tilt = abs(float(frame_stats.get("tilt_deg", 0.0)))

        # Ordered by how much capability each one costs, most damaging first.
        if dark_ratio > 0.65:
            return self._request(
                "occlusion",
                "Something is covering the camera. Please check your hand or strap is clear of the lens.",
                current)
        if brightness < 45.0:
            return self._request(
                "dark",
                "It is too dark for me to see reliably. Could you turn on a light, or I will rely on sound only.",
                current)
        if brightness > 225.0:
            return self._request(
                "glare",
                "The camera is looking straight into bright light. Turning slightly away would help me see.",
                current)
        if blur < 60.0:
            return self._request(
                "blur",
                "My view is blurred. Please hold still for a moment, or wipe the lens.",
                current)
        if tilt > 30.0:
            return self._request(
                "tilt",
                "The camera is tilted steeply. Levelling it would let me judge distances properly.",
                current)
        return ""

    def _request(self, cause: str, message: str, now: float) -> str:
        last = self._last_request.get(cause, 0.0)
        if now - last < self.COOLDOWN_S:
            return ""
        self._last_request[cause] = now
        return message

    @staticmethod
    def frame_stats(frame) -> dict:
        """Computes the statistics `assess` consumes from a BGR or grayscale frame."""
        import cv2
        import numpy as np
        if frame is None or getattr(frame, "size", 0) == 0:
            return {"mean_brightness": 0.0, "blur_variance": 0.0, "dark_ratio": 1.0, "tilt_deg": 0.0}
        gray = frame if getattr(frame, "ndim", 2) == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        return {
            "mean_brightness": float(np.mean(gray)),
            # Variance of the Laplacian is the standard focus measure.
            "blur_variance": float(cv2.Laplacian(gray, cv2.CV_64F).var()),
            "dark_ratio": float(np.count_nonzero(gray < 25)) / gray.size,
            "tilt_deg": 0.0,  # supplied by the IMU bridge when present
        }


# Feature 96: Temporal Planning Agent
class TemporalPlanningAgent:
    """Feature 96: orchestrates multi-step physical goals.

    "Navigate to the kitchen, then find the mug" is two goals with an ordering constraint, and
    the failure mode that matters is losing the second half after the first completes. This agent
    holds the plan as explicit state: a step list, a cursor, and per-step completion predicates,
    so an interruption (a hazard halt, a caregiver override) suspends the plan rather than
    discarding it.

    Decomposition is keyword-driven rather than LLM-driven, so the plan is deterministic and
    inspectable — you can always answer "what is the assistant currently trying to do".
    """

    VERBS = {
        "go": "navigate", "walk": "navigate", "navigate": "navigate", "head": "navigate",
        "find": "locate", "get": "locate", "fetch": "locate", "grab": "locate",
        "read": "read", "check": "inspect", "pour": "manipulate", "open": "manipulate",
    }

    def __init__(self):
        self.steps: list[dict] = []
        self.cursor = 0
        self.suspended = False

    def plan(self, goal_text: str) -> list:
        """Decomposes a spoken goal into ordered steps."""
        self.steps = []
        self.cursor = 0
        self.suspended = False

        if not goal_text:
            return []

        # Split on the connectives people actually use when chaining physical goals.
        clauses = re.split(r"\s*(?:,|\bthen\b|\band then\b|\bafter that\b|\band\b)\s*",
                           goal_text.strip(), flags=re.IGNORECASE)
        for clause in clauses:
            clause = clause.strip()
            if not clause:
                continue
            words = clause.lower().split()
            action = "navigate"
            for word in words:
                if word in self.VERBS:
                    action = self.VERBS[word]
                    break
            target = re.sub(r"^(go|walk|navigate|head|find|get|fetch|grab|read|check|pour|open)\b",
                            "", clause, flags=re.IGNORECASE).strip()
            # Strip *every* leading article/preposition, not just one: "to the kitchen" must
            # reduce to "kitchen" or `observe()` will never match the scene tag "kitchen".
            target = re.sub(r"^(?:(?:to|the|a|an|my|towards?|into)\s+)+", "", target,
                            flags=re.IGNORECASE).strip()
            if not target:
                continue
            self.steps.append({"action": action, "target": target, "status": "pending"})

        if self.steps:
            self.steps[0]["status"] = "active"
        return list(self.steps)

    def current_step(self) -> dict | None:
        if self.suspended or self.cursor >= len(self.steps):
            return None
        return self.steps[self.cursor]

    def observe(self, visual_tags: list) -> str:
        """Advances the plan when the active step's target appears in the scene."""
        step = self.current_step()
        if step is None:
            return ""

        tags = " ".join(str(t).lower() for t in (visual_tags or []))
        if step["target"].lower() in tags:
            step["status"] = "done"
            self.cursor += 1
            nxt = self.current_step()
            if nxt is None:
                return f"Goal complete: {step['target']} reached."
            nxt["status"] = "active"
            return f"{step['target'].capitalize()} reached. Next: {nxt['action']} {nxt['target']}."
        return ""

    def suspend(self, reason: str) -> str:
        """A hazard or override pauses the plan without destroying it."""
        if not self.steps or self.cursor >= len(self.steps):
            return ""
        self.suspended = True
        return f"Pausing '{self.steps[self.cursor]['target']}' — {reason}"

    def resume(self) -> str:
        if not self.suspended:
            return ""
        self.suspended = False
        step = self.current_step()
        return f"Resuming. Next: {step['action']} {step['target']}." if step else ""


# Feature 97: The "Devil's Advocate" Agent
class DevilsAdvocateAgent:
    """Feature 97: actively attacks the primary route to find what it missed.

    The navigation engine optimises a cost; this agent asks what the cost function does not model.
    Each critique is a concrete, checkable objection tied to the route's own properties (time of
    day, node types, edge danger costs), not generic caution — generic caution is noise, and noise
    trains users to ignore warnings.

    Returns objections ordered by severity plus a recommendation to accept, accept-with-caveats,
    or reconsider.
    """

    def critique(self, route_nodes: list, graph=None, hour_of_day: int | None = None,
                 weather: str = "clear") -> dict:
        import datetime
        hour = datetime.datetime.now().hour if hour_of_day is None else int(hour_of_day)
        objections = []

        if not route_nodes or len(route_nodes) < 2:
            return {"objections": ["No route to critique."], "recommendation": "reconsider",
                    "severity": 3}

        # 1. Length: every extra node is another decision point to get wrong.
        if len(route_nodes) > 8:
            objections.append(
                (2, f"This route has {len(route_nodes)} decision points. Each one is a chance to "
                    "lose orientation; a longer but simpler route may be safer."))

        # 2. Time of day against node types.
        if hour >= 20 or hour <= 5:
            outdoor = [n for n in route_nodes if graph is not None
                       and str(graph.nodes.get(n, {}).get("type", "")).lower() in ("outdoor", "street", "crossing")]
            if outdoor:
                objections.append(
                    (3, f"After dark this route passes {len(outdoor)} outdoor segment(s) where "
                        "the camera performs worst and foot traffic is thinnest."))

        # 3. Danger cost concentration — an average hides a single bad edge.
        if graph is not None:
            costs = []
            for a, b in zip(route_nodes, route_nodes[1:]):
                edge = graph.get_edge_data(a, b) or {}
                costs.append(float(edge.get("danger_cost", 1)))
            if len(costs) >= 2:
                worst = max(costs)
                idx = costs.index(worst)
                # Compare the worst edge against *the rest of the route*, not against an average
                # that the worst edge itself inflates — on a short path that self-inclusion is
                # enough to hide a genuinely dangerous segment.
                others = costs[:idx] + costs[idx + 1:]
                rest_mean = sum(others) / len(others) if others else 0.0
                if worst > 3 and worst >= max(rest_mean * 2.5, rest_mean + 2.0):
                    ratio_text = f"{worst / rest_mean:.1f}x" if rest_mean > 0 else "all of"
                    objections.append(
                        (3, f"One segment ({route_nodes[idx]} to {route_nodes[idx + 1]}) carries "
                            f"{ratio_text} the danger cost of the rest of the route. "
                            f"The route average hides it."))

        # 4. Weather.
        if str(weather).lower() in ("rain", "monsoon", "snow", "fog"):
            objections.append(
                (3, f"In {weather} the vision tier degrades and the ground becomes slippery. "
                    "Consider an indoor route or postponing."))

        # 5. Crossings.
        crossings = [n for n in route_nodes if "cross" in str(n).lower()]
        if len(crossings) > 1:
            objections.append(
                (3, f"This route crosses traffic {len(crossings)} times. Each crossing is the "
                    "highest-risk event in the journey."))

        if not objections:
            return {"objections": [], "recommendation": "accept", "severity": 0,
                    "summary": "I looked for problems with this route and found none worth raising."}

        objections.sort(key=lambda o: -o[0])
        severity = objections[0][0]
        return {
            "objections": [text for _, text in objections],
            "recommendation": "reconsider" if severity >= 3 and len(objections) >= 2 else "accept_with_caveats",
            "severity": severity,
            "summary": objections[0][1],
        }


# Feature 103: Epistemic Uncertainty Quantifier
class EpistemicUncertaintyQuantifier:
    """Feature 103: measures how much the AI actually doubts itself.

    True Monte Carlo dropout requires running the network N times with dropout active, which the
    C++ ONNX path does not expose. The measurable proxy — and the one that catches the same
    failure — is *temporal* disagreement: feed it the per-frame confidence for a track and it
    reports the variance. A detector that is genuinely certain produces a flat confidence trace;
    one that is guessing oscillates. Both are epistemic uncertainty; only the source differs, and
    `method` says which one produced the number.

    Above `HIGH_DOUBT` the system should defer to the cane, and it says so out loud rather than
    quietly widening a threshold.
    """

    HIGH_DOUBT = 0.10   # variance of confidence across the window
    method = "temporal-variance (not MC-dropout; the ONNX path does not expose dropout)"

    def __init__(self, window: int = 12):
        self._tracks: dict[str, collections.deque] = {}
        self._window = window

    def observe(self, track_id: str, confidence: float) -> dict:
        key = str(track_id)
        if key not in self._tracks:
            self._tracks[key] = collections.deque(maxlen=self._window)
        self._tracks[key].append(float(confidence))
        return self.quantify(key)

    def quantify(self, track_id: str) -> dict:
        history = self._tracks.get(str(track_id))
        if not history or len(history) < 3:
            return {"doubt": 0.0, "confident": True, "samples": len(history or []),
                    "method": self.method, "advice": ""}

        variance = float(statistics.pvariance(history))
        mean_conf = float(statistics.fmean(history))
        confident = variance < self.HIGH_DOUBT and mean_conf > 0.5

        advice = ""
        if not confident:
            advice = ("I am not confident about what I am seeing here. "
                      "Slow down and sweep with your cane.")

        return {"doubt": round(variance, 4), "mean_confidence": round(mean_conf, 3),
                "confident": confident, "samples": len(history),
                "method": self.method, "advice": advice}


# Feature 104: Neural Activation Watchdog
class ActivationWatchdog:
    """Feature 104: checks the detector is looking at the object, not at a shadow.

    Grad-CAM needs gradients from the network, which the exported ONNX graph does not give us.
    The classical stand-in tests the same proposition: does the detected box contain more visual
    structure than its surroundings? A real object has edge energy; a shadow, a lens flare or a
    reflection is a low-gradient region that a detector fired on for the wrong reason.

    The `method` field names the substitution explicitly so nobody reads a passing check as
    "Grad-CAM verified".
    """

    method = "[CLASSICAL] gradient-energy contrast (not Grad-CAM — ONNX exposes no gradients)"

    def check(self, frame, bbox: tuple) -> dict:
        import cv2
        import numpy as np

        unknown = {"attending": True, "evidence_ratio": 0.0, "method": self.method,
                   "note": "Insufficient data — check skipped, detection not vetoed."}
        if frame is None or getattr(frame, "size", 0) == 0:
            return unknown

        x, y, w, h = (int(v) for v in bbox)
        fh, fw = frame.shape[:2]
        x, y = max(0, x), max(0, y)
        w, h = min(w, fw - x), min(h, fh - y)
        if w <= 4 or h <= 4:
            return unknown

        gray = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        grad = cv2.Laplacian(gray, cv2.CV_32F, ksize=3)
        energy = np.abs(grad)

        inside = float(np.mean(energy[y:y + h, x:x + w]))
        mask = np.ones(gray.shape, dtype=bool)
        mask[y:y + h, x:x + w] = False
        outside = float(np.mean(energy[mask])) if np.any(mask) else 0.0

        if outside <= 1e-6:
            return unknown

        ratio = inside / outside
        # A genuine object carries at least as much structure as its background. Well below that
        # and the detector fired on a flat region — a shadow, a wall, a patch of sky.
        attending = ratio >= 0.8
        return {
            "attending": attending,
            "evidence_ratio": round(ratio, 3),
            "method": self.method,
            "note": "" if attending else
                    "Detection sits on a flat, low-structure region — possible shadow artefact.",
        }


# Feature 109: Geographic Model Drift Monitor
class GeographicDriftMonitor:
    """Feature 109: heatmaps where the AI performs poorly.

    Confidence is aggregated into a coarse geographic grid (~100 m cells at the equator), so the
    map answers "where does this thing get worse" rather than "when". That distinction matters:
    a persistent cold spot is a place to warn about *before* the user enters it, and it is the
    only signal that reveals a model that never saw this neighbourhood in training.

    A cell needs `MIN_SAMPLES` observations before it is allowed to say anything — otherwise one
    bad frame condemns a street corner.
    """

    CELL_DEGREES = 0.001   # ~111 m of latitude
    MIN_SAMPLES = 20
    DRIFT_THRESHOLD = 0.55

    def __init__(self):
        self.cells: dict[tuple, dict] = {}

    @classmethod
    def _cell_key(cls, lat: float, lon: float) -> tuple:
        return (round(float(lat) / cls.CELL_DEGREES), round(float(lon) / cls.CELL_DEGREES))

    def record(self, latitude: float, longitude: float, confidence: float) -> None:
        key = self._cell_key(latitude, longitude)
        cell = self.cells.setdefault(key, {"n": 0, "sum": 0.0, "lat": latitude, "lon": longitude})
        cell["n"] += 1
        cell["sum"] += float(confidence)

    def check(self, latitude: float, longitude: float) -> dict:
        key = self._cell_key(latitude, longitude)
        cell = self.cells.get(key)
        if not cell or cell["n"] < self.MIN_SAMPLES:
            return {"known": False, "mean_confidence": None, "drift": False, "warning": ""}

        mean_conf = cell["sum"] / cell["n"]
        drift = mean_conf < self.DRIFT_THRESHOLD
        return {
            "known": True,
            "mean_confidence": round(mean_conf, 3),
            "samples": cell["n"],
            "drift": drift,
            "warning": ("My vision has been unreliable in this area before. "
                        "Use your cane actively here.") if drift else "",
        }

    def heatmap(self) -> list:
        """Exports drift cells for the caregiver dashboard."""
        out = []
        for cell in self.cells.values():
            if cell["n"] < self.MIN_SAMPLES:
                continue
            out.append({
                "latitude": round(cell["lat"], 5),
                "longitude": round(cell["lon"], 5),
                "samples": cell["n"],
                "mean_confidence": round(cell["sum"] / cell["n"], 3),
            })
        return sorted(out, key=lambda c: c["mean_confidence"])


# Feature 115: Cognitive Load Monitoring
def closing_speed(detection: dict) -> float:
    """Z-axis (closing) velocity from a detection, whatever shape it arrived in.

    BUG-68. This read `float(d.get("velocity_z", d.get("velocity", 0)) or 0)`. The C++ core has no
    `velocity_z` key — `blind_vision` returns `velocity` as a 3-tuple `(vx, vy, vz)` — so the
    fallback handed a tuple to `float()` and raised TypeError on EVERY frame carrying a real
    detection. SC-07 caught it and degraded the whole pipeline to the spoken "System fault.
    Guidance degraded. Please stop and rely on your white cane."

    It had never fired because `blind_vision` had never loaded on any machine that ran this; the
    orchestrator only ever saw the empty-detection path. The first time the C++ tier was compiled
    and fed real frames, every frame faulted.

    C++ reports velocityZ < 0 for a closing object (see CLAUDE.md); the sign is preserved here and
    callers take abs() when they only care about speed.
    """
    raw = detection.get("velocity_z")
    if raw is None:
        raw = detection.get("velocity")
    if isinstance(raw, (list, tuple)):
        return float(raw[2]) if len(raw) >= 3 else 0.0
    if isinstance(raw, dict):
        return float(raw.get("vz", 0.0) or 0.0)
    try:
        return float(raw or 0.0)
    except (TypeError, ValueError):
        return 0.0


class CognitiveLoadMonitor:
    """Feature 115: suppresses low-value chatter exactly when the user is busiest.

    A blind pedestrian at a chaotic intersection is running at their attention limit. Adding a
    "there is a bench on your left" to that moment does not add information, it displaces
    information. This monitor scores the scene's demand and returns the minimum urgency an
    utterance must carry to be worth speaking.

    Safety invariant, and the reason the ceiling is hard-coded: load can never suppress urgency
    5. A CRITICAL alert is spoken in every condition, including maximum load.
    """

    MAX_SUPPRESSION_URGENCY = 4   # never suppress urgency 5

    def __init__(self):
        self.history = collections.deque(maxlen=10)

    def score(self, detections: list, ambient_db: float = 0.0,
              user_speed_mps: float = 1.2, hazard_count: int = 0) -> float:
        """0.0 (a quiet room) to 1.0 (a chaotic intersection)."""
        n = len(detections or [])
        moving = sum(1 for d in (detections or []) if abs(closing_speed(d)) > 0.3)

        density = min(1.0, n / 12.0)
        motion = min(1.0, moving / 6.0)
        noise = min(1.0, max(0.0, (ambient_db - 45.0) / 40.0))
        pace = min(1.0, max(0.0, (user_speed_mps - 0.6) / 1.2))
        hazard = min(1.0, hazard_count / 3.0)

        load = (density * 0.25) + (motion * 0.25) + (noise * 0.2) + (pace * 0.1) + (hazard * 0.2)
        self.history.append(load)
        # Smooth: load should reflect the situation, not a single busy frame.
        return round(float(statistics.fmean(self.history)), 3)

    def minimum_urgency(self, load: float) -> int:
        """The urgency floor an utterance must clear to be spoken at this load."""
        if load >= 0.75:
            return self.MAX_SUPPRESSION_URGENCY
        if load >= 0.5:
            return 3
        if load >= 0.3:
            return 2
        return 1

    def should_speak(self, urgency: int, load: float) -> bool:
        if urgency >= 5:
            return True   # invariant: critical alerts are never suppressed
        return int(urgency) >= self.minimum_urgency(load)


class OODDataShiftDetector:
    """Feature 106: Out-of-Distribution Data Shift Detector."""
    def __init__(self):
        self.baseline_confidence = 0.85
        self.confidence_history = collections.deque(maxlen=5)

    def check_shift(self, current_confidence: float, weather_condition: str) -> str:
        self.confidence_history.append(current_confidence)
        moving_avg = statistics.mean(self.confidence_history)
        
        if moving_avg < 0.4:
            if weather_condition in ["heavy fog", "snowstorm", "monsoon"]:
                return "SYSTEM DEGRADATION: Extreme weather is causing AI vision failure. Rely strictly on cane."
            return "SYSTEM DEGRADATION: Unknown data shift causing low confidence. Proceed with caution."
        return "AI confidence nominal."
