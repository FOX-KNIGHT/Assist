// blackbox.rs
// Feature 101: "Black Box" Flight Data Recorder

use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use tokio::fs::File;
use tokio::io::AsyncWriteExt;

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct TelemetryFrame {
    pub timestamp: u64,
    pub camera_fps: u32,
    pub active_threats: usize,
    pub user_speed_ms: f32,
    pub battery_level: u8,
}

pub struct BlackBox {
    buffer: VecDeque<TelemetryFrame>,
    max_history_seconds: usize,
    frames_per_second: usize,
}

impl BlackBox {
    pub fn new(max_history_seconds: usize, frames_per_second: usize) -> Self {
        Self {
            buffer: VecDeque::with_capacity(max_history_seconds * frames_per_second),
            max_history_seconds,
            frames_per_second,
        }
    }

    pub fn log_telemetry(&mut self, frame: TelemetryFrame) {
        if self.buffer.len() >= self.max_history_seconds * self.frames_per_second {
            self.buffer.pop_front(); // Evict oldest
        }
        self.buffer.push_back(frame);
    }

    // BUG-73 fix: this used to write to the fixed filename `crash_dump.json` via `File::create`,
    // which truncates on every call. main.rs polls every 5s and called this on every single poll
    // while confidence stayed below 0.30 — so a "flight data recorder" for an incident lasting
    // longer than one poll cycle erased its own record of that same incident, over and over,
    // while it was still in progress, leaving only whatever the last 5-second slice happened to
    // be. A timestamp in the filename means multiple incidents in one run are each preserved
    // rather than clobbering one shared file; main.rs also now gates calls with a cooldown so a
    // sustained low-confidence period produces one dump at the onset, not one every 5 seconds.
    pub async fn trigger_crash_dump(&self, reason: &str) -> std::io::Result<String> {
        let timestamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();
        let dir = std::env::var("GOVERNANCE_LOG_DIR")
            .ok()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or_else(|| ".".to_string());
        std::fs::create_dir_all(&dir)?;
        let safe_reason: String = reason
            .to_lowercase()
            .chars()
            .map(|c| {
                if c.is_ascii_alphanumeric() || c == '_' {
                    c
                } else {
                    '_'
                }
            })
            .collect();
        let filename = format!(
            "{}/crash_dump_{}_{}.json",
            dir.trim_end_matches('/'),
            safe_reason,
            timestamp
        );
        println!(
            "[RUST BLACKBOX] CRASH DETECTED: {}. Dumping telemetry asynchronously...",
            reason
        );
        let mut file = File::create(&filename).await?;

        let dump_data = serde_json::json!({
            "reason": reason,
            "timestamp": timestamp,
            "telemetry_history": self.buffer
        });

        let json_string = serde_json::to_string_pretty(&dump_data)?;
        file.write_all(json_string.as_bytes()).await?;

        println!("[RUST BLACKBOX] Dump saved to {}", filename);
        Ok(filename)
    }
}
