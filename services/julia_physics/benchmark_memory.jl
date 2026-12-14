# benchmark_memory.jl
using BenchmarkTools

include("kalman_physics.jl")
using .KalmanPhysics

println("=== Benchmarking Julia Memory Overhead ===")

function benchmark_physics()
    # Mock data
    mass = 1500.0
    vel = 15.0
    prob = 0.8
    dist = 30.0
    closing_vel = 10.0

    println("Benchmarking calculate_semantic_lethality:")
    b1 = @benchmark calculate_semantic_lethality($mass, $vel, $prob)
    display(b1)
    
    println("\nBenchmarking calculate_ttc:")
    b2 = @benchmark calculate_ttc($dist, $closing_vel)
    display(b2)
end

benchmark_physics()
