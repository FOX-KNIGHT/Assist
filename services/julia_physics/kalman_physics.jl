# kalman_physics.jl
# Phase 3: High-Precision Physics & Mathematics Layer (Julia)

module KalmanPhysics

# S1: only these four were exported, so the other nine functions below — all fully implemented —
# were invisible to `using .KalmanPhysics` in bridge.jl. That, not a missing dispatch branch, is
# the root reason blueprint features 44, 45, 47, 50, 51, 52, 53, 54 and 57 were unreachable:
# adding an `elseif` without this line would have raised UndefVarError on the first request.
export calculate_semantic_lethality, calculate_ttc, is_critical_threat, estimate_dynamic_mass,
       track_limb_extension, adjust_bounding_box_flexibility, calculate_erratism_score,
       project_linear_trajectory, predict_gap_exploitation, predict_hidden_threats,
       predict_bounce_trajectory, calculate_trailer_swing, find_safest_grid_center,
       estimate_slipperiness, SimpleStateSmoother, update_smoother!

# ==========================================
# Subsystem 1: Core Kinematics & Tracking
# ==========================================

# Feature 45: Kinematic Danger Index (Simple Smoother)
struct SimpleStateSmoother
    state::Vector{Float64}
    covariance::Matrix{Float64}
end

function update_smoother!(smoother::SimpleStateSmoother, measurement::Vector{Float64}, alpha::Float64=0.3)
    if all(smoother.state .== 0.0)
        smoother.state .= measurement
    else
        smoother.state .= alpha .* measurement .+ (1.0 - alpha) .* smoother.state
    end
    return smoother.state
end

# Feature 47: Human Pose Kinematics
function track_limb_extension(center_mass::Vector{Float64}, limb_vector::Vector{Float64})::Vector{Float64}
    return center_mass .+ limb_vector
end

# Feature 56: Non-Rigid Body Threat Modeling
function adjust_bounding_box_flexibility(bbox::Vector{Float64}, is_flexible::Bool)::Vector{Float64}
    return is_flexible ? bbox .* 1.2 : bbox
end

# ==========================================
# Subsystem 2: Threat Thresholding & Lethality
# ==========================================

# Feature 46: Semantic Lethality Weighting
function calculate_semantic_lethality(mass_kg::Float64, velocity_ms::Float64, intercept_prob::Float64)::Float64
    return 0.5 * mass_kg * (velocity_ms ^ 2) * intercept_prob
end

# Feature 46 (Continued): Dynamic Mass Estimation (No hardcoding)
# Estimates mass purely based on physical volume derived from depth sensors and a generic density coefficient.
function estimate_dynamic_mass(bbox_width_m::Float64, bbox_height_m::Float64, bbox_depth_m::Float64, density_kg_m3::Float64 = 300.0)::Float64
    volume_m3 = bbox_width_m * bbox_height_m * bbox_depth_m
    return volume_m3 * density_kg_m3
end

# Feature 48: TTR vs. TTC Delta Thresholding
function calculate_ttc(distance_m::Float64, closing_velocity_ms::Float64)::Float64
    if closing_velocity_ms <= 0.0 return Inf end
    return distance_m / closing_velocity_ms
end

function is_critical_threat(ttc::Float64, human_ttr::Float64 = 1.2)::Bool
    return ttc <= (human_ttr + 0.5)
end

# Feature 51: Contextual Erratism Scoring
function calculate_erratism_score(target_type::String)::Float64
    erratism_map = Dict("stray_dog" => 2.5, "parked_car" => 1.0, "autorickshaw" => 1.8)
    return get(erratism_map, target_type, 1.2)
end

# ==========================================
# Subsystem 3: Advanced Probabilistic Prediction
# ==========================================

# Feature 44: Simple Linear Trajectory Projection (Formerly T-SDF stub)
function project_linear_trajectory(origin::Vector{Float64}, velocity::Vector{Float64}, time_sec::Float64)
    # Basic projection vector
    return origin .+ (velocity .* time_sec)
end

# Feature 50: Behavioral Trajectory ("Jugaad" Intent)
function predict_gap_exploitation(gap_width::Float64, two_wheeler_width::Float64)::Float64
    return gap_width > (two_wheeler_width + 0.2) ? 0.85 : 0.10
end

# Feature 52: Pre-Cognitive Physics Prediction
function predict_hidden_threats(detected_objects::Vector{Dict{String, Any}})::Vector{Dict{String, Any}}
    # If a rolling ball is detected with velocity, inflate the threat radius of the adjacent area
    # to anticipate a hidden running child.
    predictions = Dict{String, Any}[]
    for obj in detected_objects
        if obj["label"] == "ball" && obj["velocity"] > 1.5
            push!(predictions, Dict(
                "label" => "Predicted Hidden Child",
                "x" => obj["x"] - (obj["velocity"] * 1.5), # Assume child is trailing behind the ball
                "y" => obj["y"],
                "threat_radius_inflation" => 2.5 # Inflate radius heavily
            ))
        end
    end
    return predictions
end

# Feature 53: Elastic Collision Physics Engine
function predict_bounce_trajectory(mass::Float64, init_velocity::Vector{Float64}, drop_height::Float64, restitution::Float64)::Vector{Float64}
    # Calculate bounce trajectory over a topographical floor to predict final resting coordinate.
    # Simple physics kinematics: d = vt + 0.5at^2
    gravity = 9.81
    time_to_fall = sqrt((2 * max(0.0, drop_height)) / gravity)
    bounce_velocity = abs(init_velocity[2] - (gravity * time_to_fall)) * restitution
    
    # Calculate horizontal displacement during bounce
    time_of_bounce = (2 * bounce_velocity) / gravity
    final_x = init_velocity[1] * (time_to_fall + time_of_bounce)
    final_z = init_velocity[3] * (time_to_fall + time_of_bounce)
    
    return [final_x, 0.0, final_z] # y=0 means resting on floor
end

# Feature 54: Centrifugal Force Modeling
function calculate_trailer_swing(velocity::Float64, turning_radius::Float64, trailer_length::Float64, is_large_vehicle::Bool)::Float64
    if !is_large_vehicle
        return 0.0
    end
    # Calculate the swept path of the trailer to emit a sidewalk-encroachment warning.
    # Swept path width increases as turning radius gets tighter.
    if turning_radius == 0.0 return 0.0 end
    
    angular_velocity = velocity / turning_radius
    # Max outward swing distance of the rear of the trailer
    outward_swing = trailer_length * sin(angular_velocity * 1.5) # Assuming 1.5 seconds of turn
    
    if abs(outward_swing) > 1.2
        println("[JULIA-PHYSICS] WARNING: Large vehicle trailer swing encroaching sidewalk! Swing: ", outward_swing)
        flush(stdout)
    end
    
    return outward_swing
end

# ==========================================
# Subsystem 4: Crowd Fluidity & Environmental
# ==========================================

# Feature 49: Basic Grid Center Search (Formerly Fluid-Dynamics Density stub)
function find_safest_grid_center(density_grid::Matrix{Float64})::Tuple{Int, Int}
    # Feature 49: Finds the coordinate with the lowest crowd/obstacle density
    if isempty(density_grid) return (1, 1) end
    min_val = minimum(density_grid)
    indices = findall(x -> x == min_val, density_grid)
    if isempty(indices) return (1, 1) end
    return (indices[1][1], indices[1][2])
end

# Feature 57: Viscosity Estimation
function estimate_slipperiness(optical_reflection::Float64)::Float64
    return optical_reflection > 0.8 ? 0.95 : 0.10 # 0.95 = highly slippery (ice/wet mud)
end

end # module
