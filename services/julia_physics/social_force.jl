# social_force.jl
# Feature 55: Pedestrian Social Force Model

module SocialForce

export calculate_repulsive_force, calculate_optimal_path

"""
Calculates the repulsive force exerted by a pedestrian on the user.
F_repulsive = A * exp((r_ij - d_ij) / B) * n_ij
where:
A, B are constants
r_ij is the sum of radii of user and pedestrian
d_ij is the distance between them
n_ij is the normalized vector pointing from pedestrian to user
"""
function calculate_repulsive_force(user_pos::Tuple{Float64, Float64}, 
                                   ped_pos::Tuple{Float64, Float64}, 
                                   user_radius::Float64=0.3, 
                                   ped_radius::Float64=0.3)
    A = 2000.0 # Force amplitude
    B = 0.08   # Falloff range
    
    dx = user_pos[1] - ped_pos[1]
    dy = user_pos[2] - ped_pos[2]
    dist = sqrt(dx^2 + dy^2)
    
    if dist == 0.0
        return (0.0, 0.0)
    end
    
    nx = dx / dist
    ny = dy / dist
    
    r_ij = user_radius + ped_radius
    
    magnitude = A * exp((r_ij - dist) / B)
    return (magnitude * nx, magnitude * ny)
end

"""
Finds the path of least resistance ("low pressure pocket") through a crowd.
"""
function calculate_optimal_path(user_pos::Tuple{Float64, Float64}, 
                                destination::Tuple{Float64, Float64}, 
                                pedestrians::Array{Tuple{Float64, Float64}, 1})
    
    total_force_x = 0.0
    total_force_y = 0.0
    
    # Attractive force towards destination
    dest_dx = destination[1] - user_pos[1]
    dest_dy = destination[2] - user_pos[2]
    dest_dist = sqrt(dest_dx^2 + dest_dy^2)
    
    if dest_dist > 0
        total_force_x += (dest_dx / dest_dist) * 1000.0 # Goal attraction
        total_force_y += (dest_dy / dest_dist) * 1000.0
    end
    
    # Repulsive forces from crowd
    for ped in pedestrians
        fx, fy = calculate_repulsive_force(user_pos, ped)
        total_force_x += fx
        total_force_y += fy
    end
    
    # Calculate resultant steering vector
    steering_mag = sqrt(total_force_x^2 + total_force_y^2)
    
    # Guard against symmetric front-cancellation right ahead in walking corridor
    blocking_front = any(p -> (p[2] > 0.0 && p[2] < 2.2 && abs(p[1]) < 0.70), pedestrians)
    if total_force_y < -1000.0
        instruction = "Stop. Dense crowd ahead."
    elseif blocking_front
        left_count = count(p -> (p[2] > 0.0 && p[2] < 3.0 && p[1] < 0.0), pedestrians)
        right_count = count(p -> (p[2] > 0.0 && p[2] < 3.0 && p[1] > 0.0), pedestrians)
        instruction = left_count <= right_count ? "Step left to pass crowd gap." : "Step right to pass crowd gap."
    elseif steering_mag < 100.0 && isempty(pedestrians)
        return (total_force_x, total_force_y, "Path clear. Continue straight.")
    elseif steering_mag < 100.0
        return (total_force_x, total_force_y, "Hold position. Obstacles balanced ahead.")
    elseif total_force_x > 500.0
        instruction = "Step right to pass crowd gap."
    elseif total_force_x < -500.0
        instruction = "Step left to pass crowd gap."
    else
        instruction = "Maintain course."
    end
    
    return (total_force_x, total_force_y, instruction)
end

end # module
