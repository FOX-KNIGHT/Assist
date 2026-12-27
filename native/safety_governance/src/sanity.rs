// Subsystem 3: AI Sanity & Fault Tolerance

// Feature 102: Real-Time Temporal Consistency Monitor
pub fn vet_yolo_inference(old_pos: f32, new_pos: f32, time_delta: f32) -> bool {
    if !old_pos.is_finite() || !new_pos.is_finite() || !time_delta.is_finite() || time_delta <= 0.0
    {
        println!("[Rust-SANITY] Non-finite or non-positive delta in inference veto check.");
        return false;
    }
    let speed = (new_pos - old_pos).abs() / time_delta;
    if !speed.is_finite() || speed > 100.0 {
        println!(
            "[Rust-SANITY] Object teleportation hallucination detected. Vetoing C++ inference."
        );
        return false;
    }
    true
}

// Feature 106: OOD Data Shift Detector
pub fn detect_ood_shift(historical_ambient_light: &[f32], current_ambient_light: f32) -> bool {
    if historical_ambient_light.is_empty() {
        return false;
    }

    let n = historical_ambient_light.len() as f32;
    let mean: f32 = historical_ambient_light.iter().sum::<f32>() / n;

    let variance: f32 = historical_ambient_light
        .iter()
        .map(|v| {
            let diff = v - mean;
            diff * diff
        })
        .sum::<f32>()
        / n;

    let std_dev = variance.sqrt();

    // If the current reading is more than 2 standard deviations away from the historical mean
    // we consider it an Out-of-Distribution shift (e.g. entering a dark tunnel or sudden heavy fog)
    if std_dev > 0.0 && (current_ambient_light - mean).abs() > (2.0 * std_dev) {
        println!("[Rust-SANITY] OOD Shift Detected! Ambient light deviates significantly from historical norm.");
        println!(
            "Historical Mean: {:.2}, Current: {:.2}, StdDev: {:.2}",
            mean, current_ambient_light, std_dev
        );
        return true;
    }

    false
}

// Feature 99: Byzantine Fault Tolerance
pub fn arbitrate_camera_swarm(cam1: bool, cam2: bool, cam3: bool) -> bool {
    // Basic majority rule for fault tolerance
    let votes =
        (if cam1 { 1 } else { 0 }) + (if cam2 { 1 } else { 0 }) + (if cam3 { 1 } else { 0 });
    if votes >= 2 {
        println!("[Rust-BFT] Swarm Arbitration complete: Threat Verified.");
        return true;
    }
    println!("[Rust-BFT] Swarm Arbitration complete: False Positive Rejected.");
    false
}
