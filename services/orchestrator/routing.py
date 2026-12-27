import time
import math
import networkx as nx

# We now use llm_factory for seamless local fallback


class RoutingEngine:
    def __init__(self, layout_file="scenarios/indoor_layout.json"):
        # Feature 1 & 118: Dynamic Graph Routing with NetworkX
        self.graph = nx.DiGraph()
        
        try:
            self.load_graph_from_json(layout_file)
        except Exception as e:
            print(f"[ROUTING INIT] Failed to load {layout_file}: {e}. Using fallback 4-edge graph.")
            # Build a mock graph representing a house layout
            # Edges have weights for time, danger (safety cost), and unfamiliarity
            self.graph.add_edge("living_room", "hallway", time_cost=10, danger_cost=2, unfamiliarity_cost=1, instruction="Proceed straight into the hallway.")
            self.graph.add_edge("hallway", "kitchen", time_cost=15, danger_cost=5, unfamiliarity_cost=2, instruction="Turn left into the kitchen.")
            self.graph.add_edge("living_room", "kitchen", time_cost=20, danger_cost=1, unfamiliarity_cost=8, instruction="Take the side door directly to the kitchen.")
            self.graph.add_edge("hallway", "door", time_cost=5, danger_cost=1, unfamiliarity_cost=1, instruction="Walk to the end of the hallway to the front door.")

        # BUG-21 fix: `from langchain.prompts import PromptTemplate` was unguarded at the end of
        # __init__. Every LLM-backed method below already degrades gracefully via `if self.llm:`,
        # but this bare import meant that on any install without langchain, constructing a
        # RoutingEngine raised ImportError — taking down ConnectionManager and therefore the whole
        # FastAPI app, purely for an optional prose-generation feature. Core A* navigation has no
        # LLM dependency and must never be gated behind one.
        try:
            from llm_factory import get_llm
            self.llm = get_llm(temperature=0.5)
        except Exception as e:
            print(f"[ROUTING] LLM unavailable ({e}). Narrative features disabled; A* routing active.")
            self.llm = None

        try:
            from langchain.prompts import PromptTemplate
            self.PromptTemplate = PromptTemplate
        except ImportError:
            print("[ROUTING] langchain not installed. Prompt-based features disabled.")
            self.PromptTemplate = None
            self.llm = None

    def load_graph_from_json(self, filepath: str):
        import json
        import os
        base_dir = os.path.dirname(__file__)
        full_path = os.path.join(base_dir, filepath)
        with open(full_path, 'r') as f:
            data = json.load(f)
        
        self.graph.clear()
        for node in data.get("nodes", []):
            self.graph.add_node(node["id"], type=node.get("type"), lat=node.get("lat"), lon=node.get("lon"))
            
        for edge in data.get("edges", []):
            self.graph.add_edge(
                edge["source"],
                edge["target"],
                time_cost=edge.get("time_cost", 10),
                danger_cost=edge.get("danger_cost", 1),
                unfamiliarity_cost=edge.get("unfamiliarity_cost", 1),
                instruction=edge.get("instruction", f"Proceed to {edge['target']}.")
            )
            # BUG-19 fix: indoor_layout.json declares every corridor in one direction only, and the
            # graph is a DiGraph. main.py defaults every route request to destination "front_door",
            # which no edge points back toward — so nx.shortest_path raised NetworkXNoPath and the
            # engine returned "[ROUTE ERROR] No valid path to front_door" on literally every frame.
            # Doorways are physically traversable both ways, so the reverse edge is now synthesised
            # unless the floor plan explicitly marks the edge one-way (e.g. an up-only escalator).
            if not edge.get("one_way", False):
                self.graph.add_edge(
                    edge["target"],
                    edge["source"],
                    time_cost=edge.get("time_cost", 10),
                    danger_cost=edge.get("danger_cost", 1),
                    unfamiliarity_cost=edge.get("unfamiliarity_cost", 1),
                    instruction=edge.get(
                        "reverse_instruction",
                        f"Turn around and proceed back to {edge['source'].replace('_', ' ')}."
                    ),
                )
        print(f"[ROUTING] Loaded real floor plan from {filepath} with "
              f"{self.graph.number_of_nodes()} nodes and {self.graph.number_of_edges()} edges.")

    @staticmethod
    def _normalize_node(name: str) -> str:
        """BUG-20 fix: callers pass human-readable names ("Living Room", "Front Door") while the
        floor plan uses snake_case ids ("living_room", "front_door"). The old code only lowercased,
        so spaced names never matched a node and silently fell through to
        "Direct navigation not found." — including in tests/test_critical_paths.py, which passed
        only because it asserted on string non-emptiness."""
        return str(name).strip().lower().replace(" ", "_").replace("-", "_")

    MAX_GPS_ACCURACY_M = 25.0
    MAX_MAP_MATCH_RADIUS_M = 150.0

    @staticmethod
    def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        r = 6371000.0
        p1, p2 = math.radians(lat1), math.radians(lat2)
        dp = math.radians(lat2 - lat1)
        dl = math.radians(lon2 - lon1)
        a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
        return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))

    # Feature 118: Multi-Objective Routing (FASTEST / SAFEST / FAMILIAR)
    def get_route(self, current_location: str = "Living Room", destination: str = None, objective: str = "SAFEST") -> str:
        """Returns the next navigation step based on Multi-Objective A* graph search."""
        if current_location.startswith("$G"):
            gps_data = self.parse_rtk_gps_nmea(current_location)
            if gps_data:
                if gps_data.get("fix_quality", 0) == 0 or gps_data.get("accuracy_m") is None:
                    return f"[ROUTE: {objective}] No GPS fix available. Proceed carefully."
                if float(gps_data["accuracy_m"]) > self.MAX_GPS_ACCURACY_M:
                    return (f"[ROUTE: {objective}] GPS accuracy too poor "
                            f"({gps_data['accuracy_m']:.1f}m). Proceed carefully.")
                closest_node = self._map_match(gps_data)
                if not closest_node:
                    return (f"[ROUTE: {objective}] Outside mapped floor plan radius "
                            f"({self.MAX_MAP_MATCH_RADIUS_M:.0f}m). Proceed carefully.")
                print(f"[ROUTING] GPS Parsed: {gps_data['latitude']}, {gps_data['longitude']}. Map-matched to: {closest_node}")
                current_location = closest_node
            else:
                return f"[ROUTE: {objective}] Invalid GPS signal. Proceed carefully."
                
        if destination is None:
            destination = "front_door" # Sensible default instead of exploration mode for MVP
            print(f"[ROUTING] No destination set. Defaulting to {destination}.")

        current_lower = self._normalize_node(current_location)
        dest_lower = self._normalize_node(destination)

        if current_lower not in self.graph or dest_lower not in self.graph:
            unknown = current_lower if current_lower not in self.graph else dest_lower
            return (f"[ROUTE: {objective}] '{unknown.replace('_', ' ')}' is not on the loaded "
                    f"floor plan. Proceed carefully.")

        if current_lower == dest_lower:
            return "You have reached your destination."
            
        weight_map = {
            "FASTEST": "time_cost",
            "SAFEST": "danger_cost",
            "FAMILIAR": "unfamiliarity_cost"
        }
        
        weight_key = weight_map.get(objective.upper(), "danger_cost")
        
        try:
            # Calculate shortest path based on the selected dynamic weight
            path = nx.shortest_path(self.graph, source=current_lower, target=dest_lower, weight=weight_key)
            
            if len(path) > 1:
                next_node = path[1]
                edge_data = self.graph.get_edge_data(current_lower, next_node)
                instruction = edge_data.get('instruction', f"Proceed to {next_node}.")
                return f"[ROUTE: {objective.upper()}] Path found. Next step: {instruction}"
            else:
                return "You have reached your destination."
                
        except nx.NetworkXNoPath:
            return f"[ROUTE ERROR] No valid path to {destination}."

    # NMEA GGA fix-quality codes, and the accuracy each actually delivers. The estimates are the
    # standard horizontal figures for each mode and exist so callers can *gate* on accuracy rather
    # than assume it.
    GPS_FIX_QUALITY = {
        0: ("no fix", None),
        1: ("standard GPS", 5.0),
        2: ("DGPS", 1.5),
        4: ("RTK fixed", 0.02),
        5: ("RTK float", 0.5),
    }

    def parse_gps_nmea(self, nmea_sentence: str) -> dict:
        """Feature 19: parses an NMEA GGA sentence into a position fix.

        PHONE-BRIDGE RENAME: this was `parse_rtk_gps_nmea`, and the name was a claim the data
        cannot support. The same function parses a u-blox ZED-F9P RTK stream (2 cm) and an
        Android phone's GNSS (3–5 m); calling it "RTK" told every reader they had centimetres
        when they might have metres, and nothing downstream checked. The phone-bridge spec is
        explicit — do not claim RTK accuracy anywhere in code, docs or UI.

        The returned dict now carries `accuracy_m` and `fix_type` so a caller can refuse to make
        a position-critical decision on a 5-metre fix. `is_rtk_fixed` is retained for the existing
        call sites and is now *only* true for genuine fix qualities 4 and 5.
        """
        if not nmea_sentence.startswith("$GNGGA") and not nmea_sentence.startswith("$GPGGA"):
            return {}

        body = nmea_sentence.strip()
        if "*" in body:
            payload, _, csum_hex = body.partition("*")
            if len(csum_hex) < 2 or not payload.startswith("$"):
                return {}
            calc = 0
            for ch in payload[1:]:
                calc ^= ord(ch)
            try:
                if calc != int(csum_hex[:2], 16):
                    return {}
            except ValueError:
                return {}
            body = payload

        parts = body.split(',')
        if len(parts) < 10 or not parts[2] or not parts[4]:
            return {}

        try:
            # Parse latitude and longitude (DDMM.MMMM -> DD.DDDD)
            lat_raw = float(parts[2])
            lat_deg = int(lat_raw / 100)
            lat_min = lat_raw - (lat_deg * 100)
            lat = lat_deg + (lat_min / 60.0)
            if parts[3] == 'S': lat = -lat

            lon_raw = float(parts[4])
            lon_deg = int(lon_raw / 100)
            lon_min = lon_raw - (lon_deg * 100)
            lon = lon_deg + (lon_min / 60.0)
            if parts[5] == 'W': lon = -lon

            if not (math.isfinite(lat) and math.isfinite(lon) and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                return {}

            fix_quality = int(parts[6])
            fix_type, accuracy_m = self.GPS_FIX_QUALITY.get(fix_quality, ("unknown", 10.0))

            # HDOP scales the nominal accuracy when the satellite geometry is poor.
            try:
                hdop = float(parts[8]) if parts[8] else 1.0
            except ValueError:
                hdop = 1.0
            if accuracy_m is not None:
                accuracy_m = round(accuracy_m * max(1.0, hdop), 3)

            alt = float(parts[9]) if parts[9] else None
            if alt is not None and not math.isfinite(alt):
                alt = None

            return {
                "latitude": lat,
                "longitude": lon,
                "fix_quality": fix_quality,
                "fix_type": fix_type,
                "accuracy_m": accuracy_m,
                "is_rtk_fixed": fix_quality in (4, 5),
                "altitude": alt,
            }
        except ValueError:
            return {}

    def parse_rtk_gps_nmea(self, nmea_sentence: str) -> dict:
        """Deprecated alias for `parse_gps_nmea`.

        Kept so no existing caller breaks; the name overstates the accuracy of every non-RTK
        source, which is why the canonical name dropped it. Prefer `parse_gps_nmea`.
        """
        return self.parse_gps_nmea(nmea_sentence)

    def full_path(self, current_location: str, destination: str, objective: str = "SAFEST") -> list:
        """Feature 118 support: the whole node sequence, not just the next step.

        `get_route` deliberately returns one instruction because that is all a walking user can
        act on. The Devil's Advocate (Feature 97) and the micro-branching planner (Feature 120)
        need the whole path to reason about, so it is exposed separately rather than by changing
        `get_route`'s contract, which main.py calls on every frame.
        """
        start = self._normalize_node(current_location)
        end = self._normalize_node(destination)
        if start not in self.graph or end not in self.graph:
            return []
        weight_key = {"FASTEST": "time_cost", "SAFEST": "danger_cost",
                      "FAMILIAR": "unfamiliarity_cost"}.get(objective.upper(), "danger_cost")
        try:
            return list(nx.shortest_path(self.graph, source=start, target=end, weight=weight_key))
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return []

    # Feature 116: Audio-Tactile Waypoints
    def drop_waypoint(self, label: str, position: tuple, heading_deg: float = 0.0) -> dict:
        """Feature 116: leaves a virtual audio breadcrumb the user can walk back to.

        Position is (x, y) in metres in the user's local frame — dead-reckoned from IMU/GPS, which
        is why the trail carries a drift estimate. A breadcrumb trail that silently accumulates
        error is worse than none, so `bearing_to_waypoint` reports the estimated drift alongside
        the bearing and the caller can degrade the instruction when it grows.
        """
        if not hasattr(self, "_waypoints"):
            self._waypoints = []
        waypoint = {
            "label": str(label),
            "x": float(position[0]),
            "y": float(position[1]),
            "heading_deg": float(heading_deg),
            "dropped_at": time.time(),
        }
        self._waypoints.append(waypoint)
        if len(self._waypoints) > 50:
            self._waypoints.pop(0)
        return waypoint

    def bearing_to_waypoint(self, current_position: tuple, label: str = "",
                            drift_rate_m_per_min: float = 0.5) -> dict:
        """Feature 116: bearing, distance and accumulated drift back to a breadcrumb."""
        waypoints = getattr(self, "_waypoints", [])
        if not waypoints:
            return {"found": False, "instruction": "I have not left any waypoints yet."}

        if label:
            matches = [w for w in waypoints if w["label"].lower() == str(label).lower()]
            if not matches:
                return {"found": False,
                        "instruction": f"I have no waypoint called {label}."}
            target = matches[-1]
        else:
            target = waypoints[-1]

        dx = target["x"] - float(current_position[0])
        dy = target["y"] - float(current_position[1])
        distance = math.hypot(dx, dy)
        bearing = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
        clock = int(round(bearing / 30.0)) % 12 or 12

        drift_m = ((time.time() - target["dropped_at"]) / 60.0) * drift_rate_m_per_min

        if drift_m > max(2.0, distance * 0.5):
            instruction = (f"{target['label']} is roughly {distance:.0f} metres away at "
                           f"{clock} o'clock, but my position estimate has drifted about "
                           f"{drift_m:.0f} metres. Treat this as a rough direction only.")
        else:
            instruction = (f"{target['label']} is {distance:.0f} metres away at {clock} o'clock.")

        return {"found": True, "label": target["label"], "distance_m": round(distance, 1),
                "bearing_deg": round(bearing, 1), "clock": clock,
                "drift_m": round(drift_m, 1), "instruction": instruction}

    # Feature 120: Tactical Micro-Branching
    def micro_branch(self, current_node: str, destination: str, blocked_edge: tuple,
                     objective: str = "SAFEST") -> dict:
        """Feature 120: when the path is suddenly blocked, offer real choices — not just 'stop'.

        Temporarily removes the blocked edge, re-solves, and presents up to two genuine
        alternatives with their honest costs, so the user makes the call rather than the machine.
        The edge is restored before returning: a parked van blocking a corridor today does not
        make that corridor permanently impassable, and mutating the floor plan for a transient
        obstruction is how a navigation graph rots.
        """
        start = self._normalize_node(current_node)
        end = self._normalize_node(destination)
        blocked = (self._normalize_node(blocked_edge[0]), self._normalize_node(blocked_edge[1]))

        if start not in self.graph or end not in self.graph:
            return {"options": [], "spoken": "I cannot re-plan from here — you are off the floor plan."}

        blocked_edges = {blocked, (blocked[1], blocked[0])}
        view = nx.restricted_view(self.graph, (), blocked_edges)

        options = []
        weight_key = {"FASTEST": "time_cost", "SAFEST": "danger_cost",
                      "FAMILIAR": "unfamiliarity_cost"}.get(objective.upper(), "danger_cost")
        try:
            paths = nx.shortest_simple_paths(view, start, end, weight=weight_key)
            for path in paths:
                if len(options) >= 2:
                    break
                cost = sum(float((view.get_edge_data(a, b) or {}).get(weight_key, 1))
                           for a, b in zip(path, path[1:]))
                first_edge = view.get_edge_data(path[0], path[1]) or {}
                options.append({
                    "path": path,
                    "cost": round(cost, 1),
                    "first_step": first_edge.get("instruction", f"Proceed to {path[1]}."),
                })
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            pass

        if not options:
            return {"options": [],
                    "spoken": ("That way is blocked and I can find no other route. "
                               "Stop, and ask someone nearby for help.")}

        if len(options) == 1:
            return {"options": options,
                    "spoken": f"Path blocked. One detour available: {options[0]['first_step']}"}

        return {
            "options": options,
            "spoken": (f"Path blocked. Two options. One: {options[0]['first_step']} "
                       f"Two: {options[1]['first_step']} Which would you like?"),
        }

    # Feature 121: Semantic Landmark Routing
    LANDMARK_PHRASES = {
        "door": "the door", "handrail": "the handrail", "railing": "the handrail",
        "wall": "the wall on your side", "corner": "the corner", "stairs": "the stairs",
        "lift": "the lift doors", "elevator": "the lift doors", "bench": "the bench",
        "pillar": "the pillar", "column": "the pillar", "counter": "the counter",
        "kerb": "the kerb", "curb": "the kerb", "gate": "the gate", "pole": "the pole",
    }

    def semantic_landmark_route(self, path_nodes: list) -> str:
        """Feature 121: guides via things the user can touch, not invisible lines.

        "Head north-east for twelve metres" is unusable without sight. "Follow the handrail to
        the corner, then the counter is on your right" is a route a person can verify with their
        hands at every step — which is exactly what makes it recoverable when they lose the
        thread. Landmarks come from each node's declared `type` and the edge's own instruction,
        so this reads the real floor plan rather than inventing scenery.
        """
        if not path_nodes or len(path_nodes) < 2:
            return "You are already there."

        legs = []
        for a, b in zip(path_nodes, path_nodes[1:]):
            edge = self.graph.get_edge_data(a, b) or {}
            node_type = str(self.graph.nodes.get(b, {}).get("type", "")).lower()
            readable = str(b).replace("_", " ")

            landmark = ""
            for key, phrase in self.LANDMARK_PHRASES.items():
                if key in node_type or key in str(b).lower():
                    landmark = phrase
                    break

            edge_instr = str(edge.get("instruction", f"continue to {readable}")).strip()
            caution_suffix = ""
            for marker in ("CAUTION:", "WARNING:"):
                if marker in edge_instr:
                    caution_suffix = " " + edge_instr[edge_instr.index(marker):].strip()
                    break

            if landmark:
                leg = f"follow {landmark} to {readable}{caution_suffix}"
                legs.append(leg.rstrip("."))
            else:
                legs.append(edge_instr.rstrip("."))

        if len(legs) == 1:
            return f"Landmark route: {legs[0]}."
        return "Landmark route: " + ", then ".join(legs) + "."

    # Feature 123: Synchronized Swarm Walking (Platoon Mode)
    def platoon_step(self, own_position: tuple, peers: list, own_speed_mps: float = 1.2) -> dict:
        """Feature 123: keeps a group of users walking as one coherent body.

        Each peer publishes (id, x, y, speed). The leader is whoever is furthest along the shared
        heading; everyone else holds a slot behind them. The output is the pace and lateral
        correction needed to keep formation, plus an explicit break-off when a peer has fallen too
        far behind — because a platoon that silently leaves someone behind is worse than walking
        alone, and that is the failure this must catch.
        """
        if not peers:
            return {"role": "solo", "pace_delta": 0.0, "lateral_m": 0.0,
                    "spoken": "No one else is walking with you."}

        try:
            ox = float(own_position[0])
            oy = float(own_position[1])
        except (TypeError, ValueError, IndexError):
            return {"role": "solo", "pace_delta": 0.0, "lateral_m": 0.0, "stragglers": [],
                    "spoken": "Platoon position unavailable."}
        if not (math.isfinite(ox) and math.isfinite(oy)):
            return {"role": "solo", "pace_delta": 0.0, "lateral_m": 0.0, "stragglers": [],
                    "spoken": "Platoon position unavailable."}

        positions = []
        valid_peers = []
        for p in peers:
            try:
                px = float(p.get("x") if p.get("x") is not None else 0.0)
                py = float(p.get("y") if p.get("y") is not None else 0.0)
            except (TypeError, ValueError):
                continue
            if math.isfinite(px) and math.isfinite(py):
                positions.append((px, py))
                valid_peers.append(p)
        if not valid_peers:
            return {"role": "solo", "pace_delta": 0.0, "lateral_m": 0.0, "stragglers": [],
                    "spoken": "No one else is walking with you."}

        leader_y = max([oy] + [p[1] for p in positions])
        is_leader = abs(leader_y - oy) < 0.5

        MAX_SEPARATION_M = 8.0
        stragglers = [p for p, (px, py) in zip(valid_peers, positions)
                      if math.hypot(px - ox, py - oy) > MAX_SEPARATION_M]
        separated_ahead = any(py - oy > MAX_SEPARATION_M for _, py in positions)

        in_group = [(px, py) for p, (px, py) in zip(valid_peers, positions)
                    if math.hypot(px - ox, py - oy) <= MAX_SEPARATION_M]
        mean_x = (ox + sum(p[0] for p in (in_group or positions))) / (len(in_group or positions) + 1)
        lateral = mean_x - ox

        safe_own_speed = own_speed_mps if math.isfinite(own_speed_mps) and own_speed_mps >= 0.0 else 1.2
        peer_speeds = []
        for p in valid_peers:
            sp = p.get("speed")
            try:
                sp_f = float(sp) if sp is not None else safe_own_speed
            except (TypeError, ValueError):
                sp_f = safe_own_speed
            peer_speeds.append(sp_f if math.isfinite(sp_f) and sp_f >= 0.0 else safe_own_speed)

        mean_speed = (safe_own_speed + sum(peer_speeds)) / (len(peer_speeds) + 1)
        pace_delta = mean_speed - safe_own_speed

        if stragglers:
            names = ", ".join(str(p.get("id", "someone")) for p in stragglers)
            spoken_msg = (
                f"Slow down — {names} has fallen behind the group."
                if not separated_ahead
                else f"Regroup — {names} has separated from the group ({'some fallen behind' if len(stragglers) > 1 else 'formation fallen behind'})."
            )
            return {"role": "leader" if is_leader else "follower",
                    "pace_delta": round(pace_delta, 2), "lateral_m": round(lateral, 2),
                    "stragglers": [str(p.get("id", "")) for p in stragglers],
                    "spoken": spoken_msg}

        parts = []
        if pace_delta > 0.15:
            parts.append("speed up slightly")
        elif pace_delta < -0.15:
            parts.append("ease off slightly")
        if abs(lateral) > 0.6:
            parts.append(f"drift {'right' if lateral > 0 else 'left'}")

        spoken = ("Holding formation." if not parts
                  else f"Platoon: {' and '.join(parts)} to stay with the group.")
        return {"role": "leader" if is_leader else "follower",
                "pace_delta": round(pace_delta, 2), "lateral_m": round(lateral, 2),
                "stragglers": [], "spoken": spoken}

    # Feature 128: Workspace Orchestration
    def workspace_orchestration(self, calendar_events: list, now: float | None = None,
                                walk_speed_mps: float = 1.0) -> dict:
        """Feature 128: turns the corporate calendar into a leave-now instruction.

        `calendar_events` are dicts of {summary, start (epoch), location (a floor-plan node)}. For
        the next event we solve the route, estimate walking time from the path's own time costs,
        and compare against the clock. The output is the only thing that matters when you cannot
        glance at a screen: leave now, or you have N minutes.

        Handles an unroutable location explicitly — "I do not know where Meeting Room 4 is" is
        useful; silently routing to the wrong room is not.
        """
        current = time.time() if now is None else float(now)

        upcoming = sorted(
            [e for e in (calendar_events or []) if float(e.get("start", 0)) > current],
            key=lambda e: float(e["start"]),
        )
        if not upcoming:
            return {"event": None, "spoken": "You have nothing else scheduled today."}

        event = upcoming[0]
        minutes_away = (float(event["start"]) - current) / 60.0
        location = str(event.get("location", "")).strip()
        summary = str(event.get("summary", "your next meeting"))

        if not location:
            return {"event": summary, "minutes_until": round(minutes_away, 1),
                    "spoken": f"{summary} starts in {minutes_away:.0f} minutes. No location is set."}

        dest = self._normalize_node(location)
        if dest not in self.graph:
            return {"event": summary, "minutes_until": round(minutes_away, 1),
                    "location_known": False,
                    "spoken": (f"{summary} starts in {minutes_away:.0f} minutes at {location}, "
                               f"but {location} is not on my floor plan.")}

        origin = getattr(self, "_last_known_node", None) or next(iter(self.graph.nodes))
        path = self.full_path(origin, dest, objective="SAFEST")
        if not path:
            return {"event": summary, "minutes_until": round(minutes_away, 1),
                    "location_known": True,
                    "spoken": (f"{summary} starts in {minutes_away:.0f} minutes at {location}, "
                               f"but I cannot find a route there from here.")}

        # time_cost is in seconds along the floor plan; add a blind-navigation margin because the
        # graph's costs assume an unobstructed walk.
        travel_s = sum(float((self.graph.get_edge_data(a, b) or {}).get("time_cost", 10))
                       for a, b in zip(path, path[1:]))
        travel_min = (travel_s / max(0.1, walk_speed_mps)) / 60.0 * 1.3

        leave_now = travel_min >= (minutes_away - 2.0)
        if leave_now:
            spoken = (f"Leave now for {summary}. It starts in {minutes_away:.0f} minutes and "
                      f"{location} is about {travel_min:.0f} minutes away.")
        else:
            spoken = (f"{summary} at {location} starts in {minutes_away:.0f} minutes. "
                      f"Leave in about {max(0.0, minutes_away - travel_min - 2.0):.0f} minutes.")

        return {"event": summary, "minutes_until": round(minutes_away, 1),
                "travel_minutes": round(travel_min, 1), "location_known": True,
                "leave_now": leave_now, "path": path, "spoken": spoken}

    # Feature 119: Exploratory "Wander" Mode
    def exploratory_wander_mode(self, scene_tags: list) -> str:
        """Describes landmarks in the scene rather than giving directions."""
        interesting_objects = [tag for tag in scene_tags if tag not in ["wall", "floor", "ceiling"]]
        if not interesting_objects:
            return "Just a quiet street ahead."
        return f"To your left, I see a {interesting_objects[0]}."

    def serendipitous_detour_generation(self, current_route_safety_score: float, nearby_pois: list) -> str:
        """
        Feature 122: Serendipitous Detour Generation via LLM.
        """
        if current_route_safety_score < 0.8 or not nearby_pois:
            return ""
            
        poi = nearby_pois[0]
        
        if self.llm:
            try:
                prompt = self.PromptTemplate.from_template(
                    "You are a friendly AI guide for a blind user. The user is on a very safe, relaxed route and just passed a {poi}. "
                    "Suggest a short, optional detour to explore this in 1 friendly sentence."
                )
                chain = prompt | self.llm
                response = chain.invoke({"poi": poi})
                return f"Optional Detour: {response.content.strip()}"
            except Exception as e:
                print(f"[LLM Detour Error] {e}")
                
        return f"Optional Detour: You are near {poi}. Would you like to explore it?"

    def generative_aesthetic_description(self, scene_tags: list) -> str:
        """
        Feature 124: Generative Aesthetic Description (Poet Mode).
        Uses Gemini LLM to generate an emotionally resonant description of the environment.
        """
        if not scene_tags:
            return "A quiet, empty space."
            
        if self.llm:
            try:
                prompt = self.PromptTemplate.from_template(
                    "You are a poetic and descriptive AI helping a visually impaired person experience the beauty of the world. "
                    "Based on these visual tags: {tags}, write a highly evocative and emotional 2-sentence description of the scene."
                )
                chain = prompt | self.llm
                response = chain.invoke({"tags": ", ".join(scene_tags)})
                return response.content.strip()
            except Exception as e:
                print(f"[LLM Poet Error] {e}")

        # Fallback
        tags_str = ", ".join(scene_tags).lower()
        if "sunset" in tags_str or "sun" in tags_str:
            return "The sun casts a warm, golden glow over the area, painting long shadows across the ground."
        return f"A vibrant scene filled with {tags_str}."

    # --- Phase 5: The Final Sweep (ADL & Routing) ---

    def route_familiarity(self, location_key: str) -> float:
        """BUG-41 support: real familiarity signal for Feature 113.

        Counts how many times this location has been seen and saturates toward 1.0. A route only
        becomes 'familiar' after roughly 40 observations, so a first-time walk gets full turn-by-turn
        guidance and a well-trodden commute progressively quiets down — which is the actual intent
        of progressive independence. Previously main.py passed a hardcoded 0.85, permanently
        tripping the silence branch.
        """
        if not hasattr(self, "_visit_counts"):
            self._visit_counts = {}
        key = self._normalize_node(location_key)
        self._visit_counts[key] = self._visit_counts.get(key, 0) + 1
        # Asymptotic n/(n+40): 10 visits -> 0.20, 40 -> 0.50, 160 -> 0.80, 320 -> 0.89
        n = float(self._visit_counts[key])
        return n / (n + 40.0)

    def progressive_independence_mode(self, route_familiarity_score: float, current_instruction: str) -> str:
        """Feature 113: Stays silent on familiar routes to train cane skills.

        Safety note: silence is only appropriate for *routine* guidance. Callers must not route
        hazard or HALT messages through this method — main.py applies it to the A* instruction only,
        before any hazard text is appended.
        """
        if route_familiarity_score > 0.8:
            return "SILENT MODE: Route is highly familiar. Rely on white cane unless critical threat emerges."
        return current_instruction

    # Feature 117: node types that count as a place to recover in. Ordered by preference —
    # somewhere staffed and indoors beats somewhere merely enclosed.
    SAFE_HAVEN_TYPES = ("pharmacy", "cafe", "police_station", "hospital", "reception",
                        "shop", "room", "entrance")

    def safe_haven_emergency_routing(self, biometric_panic: bool,
                                     current_location: str = "") -> str:
        """Feature 117: routes to a real recoverable place when the user panics.

        S13: this used to return one hardcoded sentence — "e.g. Cafe 50m ahead" — regardless of
        where the user was or what the floor plan contained. Spoken to someone mid-panic attack,
        an invented cafe sends them walking toward nothing. It now solves an actual path over the
        loaded graph and, when it cannot, says so and tells them to stop where they are.

        `current_location` may be a node id or an NMEA sentence; both are resolved the same way
        `get_route` resolves them, so callers do not need to know which they hold.
        """
        if not biometric_panic:
            return ""

        origin = current_location or getattr(self, "_last_known_node", "") or ""
        if str(origin).startswith("$G"):
            fix = self.parse_rtk_gps_nmea(origin)
            origin = self._map_match(fix) if fix else ""
        origin = self._normalize_node(origin) if origin else ""

        if origin not in self.graph:
            # Without a fix on where they are we cannot route. Standing still beside a wall is
            # genuinely the safest action, and is a real instruction rather than a fabricated one.
            return ("EMERGENCY: High stress detected. I cannot place you on the map. "
                    "Stop, step to one side out of the walkway, and stay still. "
                    "Say 'call for help' if you need someone.")

        havens = [
            node for node, data in self.graph.nodes(data=True)
            if str(data.get("type", "")).lower() in self.SAFE_HAVEN_TYPES and node != origin
        ]
        if not havens:
            return ("EMERGENCY: High stress detected. No quiet space is marked on this floor "
                    "plan. Stop where you are, step out of the walkway, and take a moment.")

        # Prefer the calmest reachable haven: lowest total danger cost, tie-broken by preference
        # order in SAFE_HAVEN_TYPES. Not the nearest — the point is somewhere to recover, and a
        # stairwell two metres away is worse than a room ten metres away.
        best = None
        for haven in havens:
            try:
                path = nx.shortest_path(self.graph, origin, haven, weight="danger_cost")
            except (nx.NetworkXNoPath, nx.NodeNotFound):
                continue
            cost = sum(float((self.graph.get_edge_data(a, b) or {}).get("danger_cost", 1))
                       for a, b in zip(path, path[1:]))
            haven_type = str(self.graph.nodes[haven].get("type", "")).lower()
            rank = (self.SAFE_HAVEN_TYPES.index(haven_type)
                    if haven_type in self.SAFE_HAVEN_TYPES else len(self.SAFE_HAVEN_TYPES))
            if best is None or (cost, rank) < (best[0], best[1]):
                best = (cost, rank, haven, path)

        if best is None:
            return ("EMERGENCY: High stress detected. I cannot reach any quiet space from here. "
                    "Stop, step out of the walkway, and stay still.")

        _, _, haven, path = best
        first_step = (self.graph.get_edge_data(path[0], path[1]) or {}).get(
            "instruction", f"Proceed to {path[1].replace('_', ' ')}.")
        return (f"EMERGENCY REROUTE: Taking you somewhere quiet — "
                f"{haven.replace('_', ' ')}, {len(path) - 1} step"
                f"{'s' if len(path) - 1 != 1 else ''} away. {first_step}")

    def _map_match(self, gps_fix: dict) -> str:
        """Shared map-matching: nearest graph node to a GPS fix, gated by fix quality & max radius."""
        if not gps_fix:
            return ""
        if gps_fix.get("fix_quality", 1) == 0:
            return ""
        acc = gps_fix.get("accuracy_m")
        if acc is not None and (not math.isfinite(float(acc)) or float(acc) > self.MAX_GPS_ACCURACY_M):
            return ""
        lat = gps_fix.get("latitude")
        lon = gps_fix.get("longitude")
        if lat is None or lon is None or not (math.isfinite(float(lat)) and math.isfinite(float(lon))):
            return ""
        closest, min_dist_m = "", float("inf")
        for node, data in self.graph.nodes(data=True):
            if data.get("lat") is None or data.get("lon") is None:
                continue
            dist_m = self._haversine_m(float(lat), float(lon), float(data["lat"]), float(data["lon"]))
            if dist_m < min_dist_m:
                min_dist_m, closest = dist_m, node
        if min_dist_m > self.MAX_MAP_MATCH_RADIUS_M:
            return ""
        return closest

    # Feature 113: Progressive Independence Mode
    class IndependenceMode:
        """Feature 113 (S6): learns which *routes* are familiar, not just which places are.

        `RoutingEngine.route_familiarity` counts frames at a node, which rises simply because the
        user stood still. Independence should be earned by completing a journey, so this counts
        finished traversals of an origin→destination pair. Five clean traversals is the point at
        which turn-by-turn narration starts getting in the way of the cane skills it should be
        building.

        Suppression applies to routine navigation only. Callers must never route hazard or HALT
        text through this — `main.py` applies it to the A* instruction before any hazard text is
        appended, the same contract `progressive_independence_mode` follows.
        """

        FAMILIARITY_THRESHOLD = 5

        def __init__(self):
            self.familiar_routes: dict[str, int] = {}

        @staticmethod
        def _key(origin: str, destination: str) -> str:
            norm = RoutingEngine._normalize_node
            return f"{norm(origin)}->{norm(destination)}"

        def record_traversal(self, origin: str, destination: str) -> int:
            key = self._key(origin, destination)
            self.familiar_routes[key] = self.familiar_routes.get(key, 0) + 1
            return self.familiar_routes[key]

        def traversals(self, origin: str, destination: str) -> int:
            return self.familiar_routes.get(self._key(origin, destination), 0)

        def should_suppress_guidance(self, origin: str, destination: str) -> bool:
            return self.traversals(origin, destination) >= self.FAMILIARITY_THRESHOLD

        def status(self, origin: str, destination: str) -> str:
            count = self.traversals(origin, destination)
            if count >= self.FAMILIARITY_THRESHOLD:
                return (f"Familiar route ({count} completed). Staying quiet so you can use your "
                        f"cane — I will still call out anything dangerous.")
            remaining = self.FAMILIARITY_THRESHOLD - count
            return f"Learning this route: {count} of {self.FAMILIARITY_THRESHOLD} completed."

    def wardrobe_matching(self, clothing_items: dict) -> str:
        """Feature 130: Analyzes fabric colors/textures for outfits using Gemini."""
        top = clothing_items.get("top", "")
        bottom = clothing_items.get("bottom", "")
        
        if not top or not bottom:
            return "Please show both pieces of clothing for a match."
            
        if self.llm:
            try:
                prompt = self.PromptTemplate.from_template(
                    "You are a fashion consultant for a visually impaired user. "
                    "Evaluate if this outfit matches well: Top is '{top}' and Bottom is '{bottom}'. "
                    "Reply in 2 short sentences. Be direct. If they clash, explicitly say they clash."
                )
                chain = prompt | self.llm
                response = chain.invoke({"top": top, "bottom": bottom})
                return response.content.strip()
            except Exception as e:
                print(f"[LLM Fashion Error] {e}")
                
        # Fallback
        if "stripe" in top.lower() and "plaid" in bottom.lower():
            return "Fashion Alert: Stripes and plaid usually clash."
        return f"Outfit check: {top} with {bottom} is a good match."

    def chair_seating_finder(self, user_position: tuple, bounding_boxes: list) -> str:
        """
        Feature 135: Scans waiting rooms for empty chairs.
        Calculates relative spatial vectors for targeting.
        user_position: (x, y) coordinates in meters.
        bounding_boxes: list of dicts with 'label', 'occupied', and spatial 'x', 'y' coordinates.
        """
        ux, uy = user_position
        empty_chairs = [b for b in bounding_boxes if b.get("label") == "chair" and not b.get("occupied", False)]
        
        if not empty_chairs:
            return "No empty seating detected."
            
        closest_chair = None
        min_distance = float('inf')
        best_angle_deg = 0
        
        for chair in empty_chairs:
            cx = chair.get("x", 0)
            cy = chair.get("y", 0)
            
            # Calculate Euclidean distance
            dist = math.sqrt((cx - ux)**2 + (cy - uy)**2)
            
            if dist < min_distance:
                min_distance = dist
                # Calculate angle (0 is straight ahead, assuming +y is forward, +x is right)
                dx = cx - ux
                dy = cy - uy
                # atan2(y, x) -> standard math, but we adjust for navigation:
                angle_rad = math.atan2(dx, dy) 
                best_angle_deg = math.degrees(angle_rad)
                closest_chair = chair
                
        if closest_chair:
            # Convert angle to clock face (12 o'clock is 0 degrees, 3 is 90)
            clock_dir = round((best_angle_deg / 30.0)) % 12
            if clock_dir == 0:
                clock_dir = 12
                
            return f"Seating found: Empty chair is {min_distance:.1f} meters away at {clock_dir} o'clock."
            
        return "No empty seating detected."

    def cyber_physical_security(self, atm_keypad_image_features: list) -> str:
        """Feature 127: Scans ATMs for illegal card skimmers."""
        if "abnormal_thickness" in atm_keypad_image_features or "loose_parts" in atm_keypad_image_features:
            return "SECURITY WARNING: Possible ATM card skimmer or fake keypad detected. Do not use this machine."
        return "ATM appears physically secure."


class ADLMonitor:
    def __init__(self):
        # Define dangerous appliance states
        self.danger_states = {
            "stove": ["red", "glowing", "fire", "smoke", "on"],
            "oven": ["hot", "glowing", "fire", "smoke", "on", "open"],
            "iron": ["hot", "plugged in"],
            "water": ["spill", "boiling"],
            "front_door": ["open", "ajar"],
            "door": ["open", "ajar"],
        }
        
        # Stateful tracking for Feature 131
        self.appliance_status = {}

    def check_appliance_state(self, visual_tags: list, thermal_temp_c: float = 0.0) -> str:
        """
        Statefully checks scene tags and thermal logic against dangerous appliance states.
        """
        # Inject thermal tags dynamically if dangerously hot
        tags_lower = [tag.lower() for tag in visual_tags]
        if thermal_temp_c > 60.0:
            tags_lower.append("hot")
            tags_lower.append("glowing")

        if not tags_lower:
            return self._check_abandoned_appliances()

        warning_msg = []
        
        # Update current state
        for appliance, dangers in self.danger_states.items():
            if appliance in tags_lower:
                is_dangerous = False
                for danger in dangers:
                    if danger in tags_lower:
                        self.appliance_status[appliance] = {"state": danger, "last_seen": time.monotonic()}
                        warning_msg.append(f"WARNING: {appliance.upper()} is {danger.upper()}!")
                        is_dangerous = True
                        break
                if not is_dangerous:
                    # Appliance is seen, but not in a dangerous state. Mark it safe.
                    if appliance in self.appliance_status:
                        del self.appliance_status[appliance]
        
        if warning_msg:
            return " | ".join(warning_msg)
            
        return self._check_abandoned_appliances()

    def _check_abandoned_appliances(self) -> str:
        """Checks if the user is leaving a dangerous appliance unattended."""
        current_time = time.monotonic()
        abandoned_warnings = []
        
        for app, info in list(self.appliance_status.items()):
            # If a dangerous appliance hasn't been seen in the last 15 seconds, assume user left the room
            if current_time - info["last_seen"] > 15:
                abandoned_warnings.append(f"CRITICAL: You left the {app.upper()} {info['state'].upper()} unattended!")
                # Remove to prevent spamming
                del self.appliance_status[app]
                
        if abandoned_warnings:
            return " | ".join(abandoned_warnings)
            
        return "Appliances appear safe."



if __name__ == "__main__":
    router = RoutingEngine()
    print("\n--- Testing Graph Routing (Fastest vs Safest) ---")
    print(router.get_route("living_room", "kitchen", objective="FASTEST"))
    print(router.get_route("living_room", "kitchen", objective="SAFEST"))
    
    print("\n--- Testing Chair Finder Geometry ---")
    boxes = [
        {"label": "chair", "occupied": True, "x": 1.0, "y": 2.0},
        {"label": "chair", "occupied": False, "x": 3.0, "y": 0.0}, # 3m right (3 o'clock)
        {"label": "chair", "occupied": False, "x": 0.0, "y": 2.0}, # 2m straight ahead (12 o'clock)
    ]
    print(router.chair_seating_finder((0, 0), boxes))
