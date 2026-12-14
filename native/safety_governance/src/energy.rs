// Subsystem 5: Energy Management

use std::sync::Arc;
use tokio::sync::Mutex;
use crate::xai::{XAIBuffer, DecisionLog};

// Feature 111: Energy-Aware Tracking
pub async fn manage_yolo_sleep_state(accelerometer_history: &[f32], xai_buffer: Arc<Mutex<XAIBuffer>>) -> bool {
    if accelerometer_history.is_empty() {
        return false;
    }
    
    // Calculate variance
    let mean: f32 = accelerometer_history.iter().sum::<f32>() / accelerometer_history.len() as f32;
    let variance: f32 = accelerometer_history.iter().map(|value| {
        let diff = mean - *value;
        diff * diff
    }).sum::<f32>() / accelerometer_history.len() as f32;
    
    if variance < 0.1 {
        println!("[Rust-ENERGY] User is stationary (Variance: {:.3}). Forcing C++ YOLO pipelines into SLEEP mode.", variance);
        
        xai_buffer.lock().await.log_decision(DecisionLog {
            timestamp: std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs(),
            subsystem: "EnergyManager".to_string(),
            action: "YOLO_SLEEP_MODE".to_string(),
            reason: format!("Accelerometer variance is below threshold (0.1): {:.3}", variance),
        });
        
        return true;
    }
    false
}

// Feature 112: Model Quantization Watchdog
//
// BUG-29 fix: main.rs's heartbeat path calls this only when `battery < 20.0` and then acts only if
// the returned mode is "INT8", but this function returned "INT8" only below 15.0. Between 15% and
// 20% the call happened, logged nothing, and produced no throttle — a silent dead band. Both sides
// now agree on one constant.
pub const LOW_BATTERY_QUANTIZE_PCT: f32 = 20.0;

pub async fn manage_quantization(battery_percentage: f32, xai_buffer: Arc<Mutex<XAIBuffer>>) -> String {
    if battery_percentage < LOW_BATTERY_QUANTIZE_PCT {
        println!("[Rust-ENERGY] Battery critical ({}%). Forcing AI models from FP16 to INT8.", battery_percentage);
        
        xai_buffer.lock().await.log_decision(DecisionLog {
            timestamp: std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs(),
            subsystem: "QuantizationWatchdog".to_string(),
            action: "SWITCH_TO_INT8".to_string(),
            reason: format!("Battery level critical: {}%", battery_percentage),
        });
        
        return String::from("INT8");
    }
    String::from("FP16")
}
