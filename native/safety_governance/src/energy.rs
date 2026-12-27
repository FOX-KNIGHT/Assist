// Subsystem 5: Energy Management

use crate::xai::{DecisionLog, XAIBuffer};
use std::sync::Arc;
use tokio::sync::Mutex;

const MIN_STATIONARY_SAMPLES: usize = 3;
const STATIONARY_MEAN_VARIANCE_THRESHOLD: f32 = 0.1;

// Feature 111: Energy-Aware Tracking
// Expects a window of pre-computed per-poll accelerometer variance values (NOT raw samples).
// Uses the mean variance across the window — computing variance-of-variances would wrongly
// classify steady walking (e.g. [2.5, 2.5, 2.5]) as 0.0 ("stationary").
pub async fn manage_yolo_sleep_state(
    variance_history: &[f32],
    xai_buffer: Arc<Mutex<XAIBuffer>>,
) -> bool {
    if variance_history.len() < MIN_STATIONARY_SAMPLES {
        return false;
    }
    if variance_history.iter().any(|v| !v.is_finite() || *v < 0.0) {
        return false;
    }

    let mean_variance: f32 = variance_history.iter().sum::<f32>() / variance_history.len() as f32;

    if mean_variance < STATIONARY_MEAN_VARIANCE_THRESHOLD {
        println!("[Rust-ENERGY] User is stationary (Mean accel variance: {:.3}). Forcing C++ YOLO pipelines into SLEEP mode.", mean_variance);

        xai_buffer.lock().await.log_decision(DecisionLog {
            timestamp: std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs(),
            subsystem: "EnergyManager".to_string(),
            action: "YOLO_SLEEP_MODE".to_string(),
            reason: format!(
                "Mean accelerometer variance is below threshold ({}): {:.3}",
                STATIONARY_MEAN_VARIANCE_THRESHOLD, mean_variance
            ),
        });

        return true;
    }
    false
}

// Feature 112: Model Quantization Watchdog
pub const LOW_BATTERY_QUANTIZE_PCT: f32 = 20.0;

pub async fn manage_quantization(
    battery_percentage: f32,
    xai_buffer: Arc<Mutex<XAIBuffer>>,
) -> String {
    if battery_percentage.is_finite() && battery_percentage < LOW_BATTERY_QUANTIZE_PCT {
        println!(
            "[Rust-ENERGY] Battery critical ({}%). Forcing AI models from FP16 to INT8.",
            battery_percentage
        );

        xai_buffer.lock().await.log_decision(DecisionLog {
            timestamp: std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs(),
            subsystem: "QuantizationWatchdog".to_string(),
            action: "SWITCH_TO_INT8".to_string(),
            reason: format!("Battery level critical: {}%", battery_percentage),
        });

        return String::from("INT8");
    }
    String::from("FP16")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn test_steady_walking_stays_awake() {
        let xai = Arc::new(Mutex::new(XAIBuffer::new(10)));
        assert!(!manage_yolo_sleep_state(&[2.5, 2.5, 2.5, 2.5], Arc::clone(&xai)).await);
        assert!(xai.lock().await.logs.is_empty());
    }

    #[tokio::test]
    async fn test_single_sample_stays_awake() {
        let xai = Arc::new(Mutex::new(XAIBuffer::new(10)));
        assert!(!manage_yolo_sleep_state(&[0.01], Arc::clone(&xai)).await);
    }

    #[tokio::test]
    async fn test_sustained_stillness_sleeps() {
        let xai = Arc::new(Mutex::new(XAIBuffer::new(10)));
        assert!(manage_yolo_sleep_state(&[0.02, 0.03, 0.04], Arc::clone(&xai)).await);
        assert_eq!(xai.lock().await.logs.len(), 1);
    }
}
