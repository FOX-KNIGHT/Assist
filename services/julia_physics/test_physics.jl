using Test

include("kalman_physics.jl")
using .KalmanPhysics

include("social_force.jl")
using .SocialForce

@testset "BLIND Julia Physics Engine Tests" begin
    @testset "Semantic Lethality" begin
        # A 1500kg car moving at 15 m/s with 0.8 intercept probability
        lethality = calculate_semantic_lethality(1500.0, 15.0, 0.8)
        @test lethality > 0.0
        @test isapprox(lethality, 135000.0)
    end

    @testset "Time-To-Collision (TTC)" begin
        ttc = calculate_ttc(30.0, 10.0)
        @test ttc == 3.0
        @test is_critical_threat(ttc) == false
        
        ttc_crit = calculate_ttc(10.0, 10.0)
        @test is_critical_threat(ttc_crit) == true
    end

    @testset "Social Force Repulsion" begin
        repulsive_force = calculate_repulsive_force((0.0, 0.0), (1.0, 1.0))
        @test repulsive_force[1] < 0.0
        @test repulsive_force[2] < 0.0
    end

    @testset "Optimal Path through Crowd" begin
        destination = (0.0, 5.0)
        pedestrians = [(1.0, 2.0), (-1.0, 3.0), (0.2, 4.0)]
        optimal_force = calculate_optimal_path((0.0, 0.0), destination, pedestrians)
        @test optimal_force[2] > 0.0 # Should generally want to move forward towards destination
    end
end

# BUG-59 regression. Python's lethality dispatch gives Julia 150 ms (`main.py`:
# `julia_req.poll(150)`). A cold bridge measured 224 ms on its first request, so the first
# high-hazard vehicle of every session silently got no TTC — and a timeout there is
# indistinguishable from Julia not running at all.
#
# This asserts the warmup helper exists and covers the request path, not just the physics:
# warming only the maths was measured to leave the first request at 278 ms, because ZMQ.recv/send
# specialise inside the serving loop. `bridge.jl` therefore performs a real socket round trip on a
# throwaway port before binding :5555. Deleting that probe reintroduces the defect.
@testset "BUG-59 cold-start warmup" begin
    bridge_src = read(joinpath(@__DIR__, "bridge.jl"), String)
    @test occursin("function warm_jit", bridge_src)
    @test occursin("warm_jit()", bridge_src)
    # The socket probe is the part that actually fixed it.
    @test occursin("5599", bridge_src)
    # Warmup must happen before the real port opens, or the first client pays the compile.
    @test findfirst("warm_jit()", bridge_src)[1] <
          findfirst("tcp://127.0.0.1:5555", bridge_src)[1]
end
