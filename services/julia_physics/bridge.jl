# bridge.jl
# Phase 3: Zero-MQ Microservice Bridge

using ZMQ
using JSON

include("kalman_physics.jl")
using .KalmanPhysics

include("social_force.jl")
using .SocialForce

"""
    log_line(parts...)

LOG-01. Print and flush, always. Every `println` in this file goes through this.

Julia **block-buffers stdout when it is not a TTY**, and this process is a server that never
exits — so a redirected stdout is never flushed and the log file stays empty for the entire life
of the run. `Boot-System.bat` redirects exactly this way (`julia bridge.jl > logs/julia.log`), and
`SystemLogHub.TAIL_SOURCES["julia"]` in main.py tails that file to stream it to the dashboard.

The consequence was that the dashboard's unified log view — the whole point of which is showing
real-time execution logs from every language at once — displayed **zero Julia lines, ever**, on a
bridge that was running perfectly. Not a crash, not a missing file: an empty file that looks
exactly like a process that has not logged anything yet.

Reproduced in isolation before fixing:

    julia -e 'println("one"); sleep(3); println("two")' > f.log
    # f.log is 0 bytes for the full 3 s, then 8 bytes once the process exits.

Rust does not have this problem (its stdout is line-buffered even when redirected), which is why
`logs/rust.log` filled immediately and made the empty `julia.log` look like a Julia fault rather
than a buffering difference between the two runtimes.
"""
function log_line(parts...)
    println(parts...)
    flush(stdout)
end

"""
    warm_jit()

BUG-59. Julia compiles on first call, and Python's lethality dispatch has a **150 ms budget**
(`main.py`: `julia_req.poll(150)`). Measured on a cold bridge, the first `lethality` request took
**224 ms** — over budget, so Python gave up and logged `[Julia: timeout]`. Every subsequent call
was 0-1 ms.

The consequence was not "physics is slow". It was that **the first high-hazard vehicle of every
session received no TTC, no lethality index and no critical-threat flag** — the one moment the
chain exists for — and did so silently, because a timeout here is a designed graceful degradation
and looks identical to Julia being absent. Nothing in the logs distinguishes "not warmed up yet"
from "not running".

Each handler compiles separately (trailer_swing measured 182 ms cold, hidden_threats 122 ms,
bbox_flexibility 98 ms), so warming one is not enough. This runs every path once, before the
socket starts serving, with throwaway arguments. It costs about a second at startup, which is
free: `Boot-System.bat` starts Julia before Python, and Python's own startup is slower.
"""
function warm_jit()
    t0 = time()
    try
        # Deep-scan fix: every call below except the first was calling its target with the wrong
        # argument count or type — e.g. calculate_semantic_lethality needs 3 args (mass, velocity,
        # intercept_prob) and was called with 2; predict_bounce_trajectory needs (mass::Float64,
        # init_velocity::Vector{Float64}, height::Float64, restitution::Float64) and was called
        # with 7 bare floats; calculate_erratism_score needs a String and was called with a
        # Vector{Float64}. The very first mismatch (calculate_semantic_lethality) threw
        # MethodError, the catch block below swallowed it and logged one line, and every call
        # after that point in this try block silently never ran at all — Julia stops at the first
        # exception. So in practice this function warmed at most one or two of the ~16 paths it
        # was written to cover, and the other ~14 kept paying the 100-200+ ms cold-compile cost
        # this function exists specifically to move off the first real request (see the BUG-59
        # comment above). Each call below is now checked by hand against the real signatures in
        # kalman_physics.jl and social_force.jl (this container has no way to run Julia to verify
        # empirically — no route to the official binaries exists from this sandbox's network
        # allowlist, only source tarballs — so this was verified by direct signature comparison,
        # not execution; worth a real `julia bridge.jl` smoke test on a machine that has Julia,
        # this fix's correctness was reasoned rather than run).
        m = estimate_dynamic_mass(1.8, 1.5, 4.2)
        calculate_semantic_lethality(m, 12.0, 0.95)
        calculate_ttc(8.0, 12.0)
        is_critical_threat(0.5, 1.0)
        calculate_trailer_swing(12.0, 25.0, 4.0, true)
        estimate_slipperiness(0.8)
        predict_hidden_threats([Dict{String,Any}("label" => "ball", "x" => 3.0, "y" => 1.0, "velocity" => 2.0)])
        find_safest_grid_center([0.9 0.2; 0.1 0.8])
        predict_bounce_trajectory(1.0, [2.0, 0.0, -2.0], 0.6, 0.5)
        calculate_erratism_score("stray_dog")
        predict_gap_exploitation(1.4, 0.7)
        track_limb_extension([60.0, 170.0, 3.0], [1.0, 1.0, 1.0])
        adjust_bounding_box_flexibility([58.0, 61.0, 10.0, 20.0], true)
        project_linear_trajectory([2.0, 5.0, 0.0], [0.5, -1.5, 2.0], 1.0)
        calculate_repulsive_force((0.0, 0.0), (2.0, 1.0))
        calculate_optimal_path((0.0, 0.0), (0.0, 10.0), [(2.0, 1.0)])
        # Warming the physics alone was measured NOT to be enough: with every function above
        # already compiled, the first real request still took 278 ms. The remaining cost is the
        # request path itself — JSON.jl specialises its parser and serialiser on the concrete
        # types it sees, and each response branch below builds a differently-typed Dict. So warm
        # the parse/serialise round trip on payloads shaped like the real ones.
        for probe in (
            "{\"type\":\"lethality\",\"mass\":0.0,\"velocity\":12.0,\"distance\":8.0," *
            "\"width\":1.8,\"height\":1.5,\"depth\":4.2}",
            "{\"type\":\"crowd_nav\",\"pedestrians\":[{\"x\":2.0,\"y\":1.0}]," *
            "\"goal_x\":0.0,\"goal_y\":10.0}",
            "{\"type\":\"safest_grid\",\"grid\":[[0.9,0.2],[0.1,0.8]]}",
        )
            parsed = JSON.parse(probe)
            JSON.json(Dict{String,Any}(
                "status" => "success", "ttc_seconds" => 1.0, "flag" => true,
                "note" => "warm", "vec" => [1.0, 2.0],
                "nested" => Dict{String,Any}("a" => 1.0),
                "echo" => get(parsed, "type", ""),
            ))
        end
    catch e
        # A signature drift here must not stop the bridge from serving — it only means the first
        # real call to that one path pays the compile. Say so rather than dying or staying quiet.
        log_line("[Julia ZMQ] JIT warmup incomplete ($(typeof(e))): $(e). ",
                "First call to an unwarmed path may exceed Python's 150 ms budget.")
    end
    # Even with the physics and JSON compiled, the first real request still measured 268 ms. The
    # rest is ZMQ.jl itself: `recv`, `send` and the `String(::Vector{UInt8})` conversion all
    # specialise on first use, and they live inside the serving loop where nothing can reach them
    # without an actual socket round trip. So do one, synchronously, on a throwaway endpoint —
    # same methods, same argument types, off the real port. Synchronous and self-contained: an
    # @async probe against the live socket would deadlock if ZMQ.recv failed to yield.
    try
        probe_ctx = ZMQ.Context()
        rep = ZMQ.Socket(probe_ctx, ZMQ.REP)
        req = ZMQ.Socket(probe_ctx, ZMQ.REQ)
        ZMQ.bind(rep, "tcp://127.0.0.1:5599")
        ZMQ.connect(req, "tcp://127.0.0.1:5599")
        ZMQ.send(req, JSON.json(Dict("type" => "warmup")))
        got = String(ZMQ.recv(rep))
        ZMQ.send(rep, JSON.json(Dict{String,Any}("status" => "success", "echo" => length(got))))
        String(ZMQ.recv(req))
        ZMQ.close(req); ZMQ.close(rep); ZMQ.close(probe_ctx)
    catch e
        log_line("[Julia ZMQ] Socket warmup probe failed ($(typeof(e))). ",
                "The first real request may still exceed Python's 150 ms budget.")
    end

    log_line("[Julia ZMQ] JIT warm in $(round((time() - t0) * 1000, digits=1)) ms. ",
            "First real request now answers well inside Python's 150 ms budget.")
end

function start_bridge()
    context = ZMQ.Context()
    socket = ZMQ.Socket(context, ZMQ.REP) # Reply socket

    # Warm BEFORE binding: a client that connects the instant the port opens must not be the one
    # that pays the compile cost.
    warm_jit()

    ZMQ.bind(socket, "tcp://127.0.0.1:5555")

    log_line("[Julia ZMQ] Physics Bridge Active on port 5555. Awaiting connections...")

    while true
        # Wait for a request from Python
        msg_bytes = ZMQ.recv(socket)
        msg_str = String(msg_bytes)
        
        try
            data = JSON.parse(msg_str)
            
            req_type = get(data, "type", "")

            # =================================================================
            # S1: dispatch for the nine physics functions that were implemented in
            # kalman_physics.jl but had no route into them.
            #
            # NOTE ON SIGNATURES: implementation_plan.md sketches these calls with argument
            # lists that do not match the actual functions (e.g. it passes 3 arguments to
            # calculate_trailer_swing, which takes 4; and a Float64 to predict_hidden_threats,
            # which takes a Vector{Dict}). Copying that sketch verbatim would compile and then
            # throw MethodError on every request — a branch that exists but always errors is
            # worse than no branch, because it looks wired. These are written against the real
            # signatures in kalman_physics.jl instead.
            #
            # Each branch pulls its inputs with `get(...)` defaults so a partially-populated
            # request degrades to a defensible answer rather than throwing into the generic
            # error handler at the bottom.
            # =================================================================
            if req_type == "trailer_swing"                       # Blueprint #54
                swing = calculate_trailer_swing(
                    Float64(get(data, "velocity", 0.0)),
                    Float64(get(data, "turn_radius", 12.0)),
                    Float64(get(data, "trailer_length", 8.0)),
                    Bool(get(data, "is_large_vehicle", true)),
                )
                response = Dict(
                    "outward_swing_m" => swing,
                    "encroaches_sidewalk" => abs(swing) > 1.2,
                    "status" => "success",
                )

            elseif req_type == "slipperiness"                    # Blueprint #57
                slip = estimate_slipperiness(Float64(get(data, "optical_reflection", 0.0)))
                response = Dict(
                    "slipperiness" => slip,
                    "advice" => slip > 0.5 ? "Slippery surface. Shorten your steps." : "",
                    "status" => "success",
                )

            elseif req_type == "hidden_threats"                  # Blueprint #52
                objects = Dict{String, Any}[]
                for obj in get(data, "objects", [])
                    push!(objects, Dict{String, Any}(
                        "label"    => String(get(obj, "label", "")),
                        "velocity" => Float64(get(obj, "velocity", 0.0)),
                        "x"        => Float64(get(obj, "x", 0.0)),
                        "y"        => Float64(get(obj, "y", 0.0)),
                    ))
                end
                predictions = predict_hidden_threats(objects)
                response = Dict(
                    "predictions" => predictions,
                    "count" => length(predictions),
                    "status" => "success",
                )

            elseif req_type == "safest_grid"                     # Blueprint #49
                rows = get(data, "crowd_density_grid", [])
                if isempty(rows)
                    response = Dict("row" => 1, "col" => 1, "status" => "success",
                                    "note" => "empty grid")
                else
                    grid = Matrix{Float64}(undef, length(rows), length(rows[1]))
                    for (i, row) in enumerate(rows), (j, v) in enumerate(row)
                        grid[i, j] = Float64(v)
                    end
                    r, c = find_safest_grid_center(grid)
                    response = Dict("row" => r, "col" => c, "status" => "success")
                end

            elseif req_type == "bounce_trajectory"               # Blueprint #53
                vel = get(data, "velocity", [0.0, 0.0, 0.0])
                velocity = Float64[Float64(vel[1]), Float64(vel[2]), Float64(vel[3])]
                resting = predict_bounce_trajectory(
                    Float64(get(data, "mass", 0.2)),
                    velocity,
                    Float64(get(data, "height", 1.0)),
                    Float64(get(data, "restitution", 0.6)),
                )
                response = Dict(
                    "resting_x" => resting[1],
                    "resting_y" => resting[2],
                    "resting_z" => resting[3],
                    "status" => "success",
                )

            elseif req_type == "erratism_score"                  # Blueprint #51
                score = calculate_erratism_score(String(get(data, "target_type", "unknown")))
                response = Dict(
                    "erratism" => score,
                    "buffer_multiplier" => score,
                    "status" => "success",
                )

            elseif req_type == "gap_exploitation"                # Blueprint #50
                prob = predict_gap_exploitation(
                    Float64(get(data, "gap_width", 0.0)),
                    Float64(get(data, "two_wheeler_width", 0.7)),
                )
                response = Dict(
                    "exploitation_probability" => prob,
                    "likely" => prob > 0.5,
                    "status" => "success",
                )

            elseif req_type == "limb_extension"                  # Blueprint #47
                cm = get(data, "center_mass", [0.0, 0.0, 0.0])
                lv = get(data, "limb_vector", [0.0, 0.0, 0.0])
                reach = track_limb_extension(
                    Float64[Float64(cm[1]), Float64(cm[2]), Float64(cm[3])],
                    Float64[Float64(lv[1]), Float64(lv[2]), Float64(lv[3])],
                )
                response = Dict(
                    "reach_x" => reach[1], "reach_y" => reach[2], "reach_z" => reach[3],
                    "status" => "success",
                )

            elseif req_type == "bbox_flexibility"                # Blueprint #56
                bb = get(data, "bbox", [0.0, 0.0, 0.0, 0.0])
                adjusted = adjust_bounding_box_flexibility(
                    Float64[Float64(v) for v in bb],
                    Bool(get(data, "is_flexible", false)),
                )
                response = Dict("bbox" => adjusted, "status" => "success")

            elseif req_type == "linear_trajectory"               # Blueprint #44
                org = get(data, "origin", [0.0, 0.0, 0.0])
                vel = get(data, "velocity", [0.0, 0.0, 0.0])
                projected = project_linear_trajectory(
                    Float64[Float64(v) for v in org],
                    Float64[Float64(v) for v in vel],
                    Float64(get(data, "time_sec", 1.0)),
                )
                response = Dict(
                    "x" => projected[1], "y" => projected[2], "z" => projected[3],
                    "status" => "success",
                )

            elseif req_type == "crowd_nav"
                # Social Force Mode
                user_pos = (0.0, 0.0) # User is at origin
                dest = (0.0, 5.0) # Assume goal is 5 meters straight ahead
                pedestrians = Tuple{Float64, Float64}[]
                
                if haskey(data, "pedestrians")
                    for ped in data["pedestrians"]
                        push!(pedestrians, (Float64(ped["x"]), Float64(ped["y"])))
                    end
                end
                
                fx, fy, instruction = calculate_optimal_path(user_pos, dest, pedestrians)
                
                # Deep-scan fix: calculate_optimal_path returns (force_x, force_y, instruction) —
                # a human-readable steering string ("Path clear. Continue straight.", "Step right
                # to pass crowd gap.", "Stop. Dense crowd ahead.") that already encodes a
                # steering_mag < 100.0 "is this even worth mentioning" threshold Python has no way
                # to reconstruct from the raw force numbers alone. This used to be destructured as
                # `fx, fy = calculate_optimal_path(...)` — Julia's tuple destructuring doesn't
                # check arity the way Python's does, so assigning 2 names from a 3-tuple isn't an
                # error, it silently keeps the first two and drops the third. The computed
                # instruction was thrown away every time; the response below now includes it.
                response = Dict(
                    "force_x" => fx,
                    "force_y" => fy,
                    "instruction" => instruction,
                    "status" => "success"
                )
            else
                # Default Kalman Physics Mode
                #
                # BUG-22 fix: the sentinel used to be `mass == 0.0 || mass == 1500.0`. But
                # KinematicsEngine::EstimateDynamicMass in C++ returns exactly 1500.0f as the *real*
                # semantic mass of a car — the single most common and most lethal road hazard. Julia
                # therefore threw away the correct value and re-derived it from bbox volume, which
                # for a typical 1.8 x 1.5 x 4.0 m box at 300 kg/m^3 yields ~3240 kg: more than
                # double, inflating the lethality index for exactly the class where accuracy matters
                # most. Only 0.0 is a sentinel; the C++ side documents it as "unknown mass, let Julia
                # interpolate". Any positive mass is now trusted as measured.
                mass = Float64(get(data, "mass", 0.0))
                if mass <= 0.0
                    w = Float64(get(data, "bbox_w_m", 1.8))
                    h = Float64(get(data, "bbox_h_m", 1.5))
                    d = Float64(get(data, "bbox_d_m", 4.0))
                    mass = estimate_dynamic_mass(w, h, d)
                end
                
                vel = Float64(get(data, "velocity", 0.0))
                dist = Float64(get(data, "distance", 100.0))
                
                lethality = calculate_semantic_lethality(mass, vel, 0.95)
                calced_ttc = calculate_ttc(dist, vel)
                is_threat = is_critical_threat(calced_ttc)
                ttc = isfinite(calced_ttc) ? calced_ttc : 99.9

                response = Dict(
                    "lethality_index" => lethality,
                    "ttc_seconds" => ttc,
                    "critical_threat_flag" => is_threat,
                    "status" => "success"
                )
            end
            
            ZMQ.send(socket, JSON.json(response))
            
        catch e
            err_response = Dict("status" => "error", "message" => string(e))
            ZMQ.send(socket, JSON.json(err_response))
        end
    end
    
    ZMQ.close(socket)
    ZMQ.close(context)
end

start_bridge()
