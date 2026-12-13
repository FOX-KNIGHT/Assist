"""Mock of the Julia physics tier (ZMQ REP :5555) for development without a Julia install.

S1: the previous version answered every request with the same lethality/TTC payload, whatever
was asked. Once `bridge.jl` grew dispatch branches for the nine formerly-unreachable physics
functions, that made the mock actively misleading — a `trailer_swing` request came back with a
`ttc_seconds` field and no `encroaches_sidewalk`, so code testing against the mock exercised a
contract the real bridge does not have.

This mirrors `bridge.jl`'s response shape per request type. Every reply carries
`"status": "success (MOCK)"` so nothing downstream can mistake it for real physics — the same
honesty rule the rest of the repo follows.
"""

import json
import math

import zmq


def handle(data: dict) -> dict:
    req_type = data.get("type", "")

    if req_type == "trailer_swing":                      # Blueprint #54
        velocity = float(data.get("velocity", 0.0))
        radius = max(0.1, float(data.get("turn_radius", 12.0)))
        length = float(data.get("trailer_length", 8.0))
        swing = length * math.sin((velocity / radius) * 1.5)
        return {"outward_swing_m": swing, "encroaches_sidewalk": abs(swing) > 1.2}

    if req_type == "slipperiness":                       # Blueprint #57
        slip = 0.95 if float(data.get("optical_reflection", 0.0)) > 0.8 else 0.10
        return {"slipperiness": slip,
                "advice": "Slippery surface. Shorten your steps." if slip > 0.5 else ""}

    if req_type == "hidden_threats":                     # Blueprint #52
        predictions = [
            {"label": "Predicted Hidden Child",
             "x": float(o.get("x", 0)) - float(o.get("velocity", 0)) * 1.5,
             "y": float(o.get("y", 0)),
             "threat_radius_inflation": 2.5}
            for o in data.get("objects", [])
            if o.get("label") == "ball" and float(o.get("velocity", 0)) > 1.5
        ]
        return {"predictions": predictions, "count": len(predictions)}

    if req_type == "safest_grid":                        # Blueprint #49
        grid = data.get("crowd_density_grid", [])
        if not grid:
            return {"row": 1, "col": 1, "note": "empty grid"}
        best = min(((r, c, v) for r, row in enumerate(grid) for c, v in enumerate(row)),
                   key=lambda t: t[2])
        return {"row": best[0] + 1, "col": best[1] + 1}

    if req_type == "bounce_trajectory":                  # Blueprint #53
        vel = data.get("velocity", [0.0, 0.0, 0.0])
        height = float(data.get("height", 1.0))
        restitution = float(data.get("restitution", 0.6))
        t_fall = math.sqrt(max(0.0, 2 * height) / 9.81)
        bounce_v = abs(float(vel[1]) - 9.81 * t_fall) * restitution
        t_bounce = (2 * bounce_v) / 9.81
        return {"resting_x": float(vel[0]) * (t_fall + t_bounce),
                "resting_y": 0.0,
                "resting_z": float(vel[2]) * (t_fall + t_bounce)}

    if req_type == "erratism_score":                     # Blueprint #51
        table = {"stray_dog": 2.5, "parked_car": 1.0, "autorickshaw": 1.8}
        score = table.get(str(data.get("target_type", "")), 1.2)
        return {"erratism": score, "buffer_multiplier": score}

    if req_type == "gap_exploitation":                   # Blueprint #50
        gap = float(data.get("gap_width", 0.0))
        width = float(data.get("two_wheeler_width", 0.7))
        prob = 0.85 if gap > (width + 0.2) else 0.10
        return {"exploitation_probability": prob, "likely": prob > 0.5}

    if req_type == "limb_extension":                     # Blueprint #47
        cm = data.get("center_mass", [0.0, 0.0, 0.0])
        lv = data.get("limb_vector", [0.0, 0.0, 0.0])
        reach = [float(a) + float(b) for a, b in zip(cm, lv)]
        return {"reach_x": reach[0], "reach_y": reach[1], "reach_z": reach[2]}

    if req_type == "bbox_flexibility":                   # Blueprint #56
        bbox = [float(v) for v in data.get("bbox", [0.0, 0.0, 0.0, 0.0])]
        if data.get("is_flexible"):
            bbox = [v * 1.2 for v in bbox]
        return {"bbox": bbox}

    if req_type == "linear_trajectory":                  # Blueprint #44
        org = data.get("origin", [0.0, 0.0, 0.0])
        vel = data.get("velocity", [0.0, 0.0, 0.0])
        t = float(data.get("time_sec", 1.0))
        p = [float(o) + float(v) * t for o, v in zip(org, vel)]
        return {"x": p[0], "y": p[1], "z": p[2]}

    if req_type == "crowd_nav":                          # Blueprint #49/55
        peds = data.get("pedestrians", [])
        fx = -sum(float(p.get("x", 0)) for p in peds) * 100.0
        fy = 50.0 * len(peds)
        return {"force_x": fx, "force_y": fy}

    # Default: the lethality/TTC path bridge.jl falls through to.
    velocity = max(float(data.get("velocity", 1.0)), 0.1)
    distance = float(data.get("distance", 30.0))
    mass = float(data.get("mass", 0.0))
    if mass <= 0.0:
        mass = (float(data.get("bbox_w_m", 1.8)) * float(data.get("bbox_h_m", 1.5))
                * float(data.get("bbox_d_m", 4.0)) * 300.0)
    ttc = distance / velocity
    return {"lethality_index": 0.5 * mass * velocity ** 2 * 0.95,
            "ttc_seconds": ttc,
            "critical_threat_flag": ttc <= 1.7}


def main() -> None:
    context = zmq.Context()
    socket = context.socket(zmq.REP)
    socket.bind("tcp://127.0.0.1:5555")
    print("[Mock Julia] Physics Bridge Active on port 5555. Awaiting connections...")
    print("[Mock Julia] THIS IS A MOCK — every reply is tagged 'success (MOCK)'.")

    try:
        while True:
            data = json.loads(socket.recv())
            print(f"[Mock Julia] {data.get('type', 'lethality')} <- {data}")
            try:
                response = handle(data)
                response["status"] = "success (MOCK)"
            except Exception as e:
                response = {"status": "error", "message": f"{type(e).__name__}: {e}"}
            socket.send_json(response)
    except KeyboardInterrupt:
        print("[Mock Julia] Stopping bridge.")
    finally:
        socket.close()
        context.term()


if __name__ == "__main__":
    main()
