// Subsystem 2: The Black Box & External Telemetry

use serde_json::json;
use std::time::{SystemTime, UNIX_EPOCH};
use tokio::fs::OpenOptions;
use tokio::io::AsyncWriteExt;

// Feature 129: Civic Accessibility Auditor
pub async fn log_broken_sidewalk(lat: f64, lon: f64) {
    println!(
        "[Rust-CIVIC] Logging pothole at coordinates {}, {} to municipal JSON report.",
        lat, lon
    );

    let report = json!({
        "timestamp": SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs(),
        "type": "BROKEN_SIDEWALK",
        "latitude": lat,
        "longitude": lon,
        "severity": "HIGH",
    });

    let dir = std::env::var("GOVERNANCE_LOG_DIR")
        .ok()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| ".".to_string());
    let _ = std::fs::create_dir_all(&dir);
    let path = format!(
        "{}/civic_accessibility_report.json",
        dir.trim_end_matches('/')
    );
    match OpenOptions::new()
        .create(true)
        .append(true)
        .open(&path)
        .await
    {
        Ok(mut file) => {
            let mut data_str = report.to_string();
            data_str.push('\n');
            if let Err(e) = file.write_all(data_str.as_bytes()).await {
                println!("[Rust-CIVIC Error] Failed to write to log: {}", e);
            }
        }
        Err(e) => {
            println!("[Rust-CIVIC Error] Failed to open civic report file: {}", e);
        }
    }
}

// Feature 20: Tactile Braille Smartwatch Interface
//
// BUG-75 fix: the source comment already said this was mocked, but the two printed lines read
// like a live integration to anyone watching runtime logs instead of source — "Starting BLE GATT
// Server..." followed by "...initialized..." with no hint that no bluer/bluez dependency exists
// anywhere in Cargo.toml and nothing is actually listening. This is the same "log claims a
// success that didn't happen" shape as the project's other honesty-pattern fixes elsewhere, just
// not yet applied here. The log lines now say MOCK themselves, not just the source comment.
pub async fn start_braille_gatt_server() {
    println!("[Rust-BLE][MOCK] Simulating BLE GATT Server startup for Refreshable Braille Displays (no bluer/bluez dependency wired yet — this does not listen for real hardware).");
    tokio::time::sleep(tokio::time::Duration::from_secs(1)).await;
    println!("[Rust-BLE][MOCK] Simulated GATT Characteristic 'Braille Output' UUID 0000ffe1-0000-1000-8000-00805f9b34fb — placeholder only, not a real BLE advertisement.");
}
