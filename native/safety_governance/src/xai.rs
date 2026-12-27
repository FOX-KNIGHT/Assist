use serde::{Deserialize, Serialize};
use std::collections::VecDeque;

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct DecisionLog {
    pub timestamp: u64,
    pub subsystem: String,
    pub action: String,
    pub reason: String,
}

// Feature 108: Explainable AI / XAI Buffer
//
// BUG-27 fix: the field was named `buffer` and was private, but the unit tests in main.rs index
// `lock.logs[0].action` and read `lock.logs.len()`. No such field existed, so `cargo test` failed
// to *compile* — meaning the entire test-rust CI job had never produced a passing result, and the
// two governance tests it contains had never actually run. Renamed to `logs` and made readable so
// the existing assertions compile and exercise real behaviour.
pub struct XAIBuffer {
    pub logs: VecDeque<DecisionLog>,
    capacity: usize,
}

impl XAIBuffer {
    pub fn new(capacity: usize) -> Self {
        Self {
            logs: VecDeque::with_capacity(capacity),
            capacity,
        }
    }

    pub fn log_decision(&mut self, decision: DecisionLog) {
        if self.logs.len() >= self.capacity {
            self.logs.pop_front();
        }
        println!(
            "[Rust-XAI] Decision Logged: [{}] {} -> {}",
            decision.subsystem, decision.action, decision.reason
        );
        self.logs.push_back(decision);
    }

    pub fn get_recent_decisions(&self) -> Vec<DecisionLog> {
        self.logs.iter().cloned().collect()
    }

    pub fn len(&self) -> usize {
        self.logs.len()
    }

    pub fn is_empty(&self) -> bool {
        self.logs.is_empty()
    }
}
