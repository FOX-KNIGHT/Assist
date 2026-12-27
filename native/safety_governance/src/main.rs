pub mod blackbox;
pub mod energy;
pub mod privacy;
pub mod sanity;
pub mod telemetry;
pub mod xai;

use blackbox::{BlackBox, TelemetryFrame};
use std::sync::Arc;
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt};
use tokio::net::TcpListener;
use tokio::sync::Mutex;
use tokio::time::sleep;

use std::sync::atomic::{AtomicU64, Ordering};
use xai::{DecisionLog, XAIBuffer};

static LAST_SOS_DISPATCH: AtomicU64 = AtomicU64::new(0);
// BUG-72 fix: the EEG P300 panic path had no de-duplication at all, unlike the confidence-based
// Guardian Angel trigger below. A neural panic spike tends to show up across several consecutive
// EEG samples, not just one, so without this a real panic event fired one Twilio SMS per packet —
// a burst of duplicate emergency messages instead of one. Kept as its own atomic (not shared with
// LAST_SOS_DISPATCH) because a confidence-critical alert and a neural-panic alert are different
// signals a caregiver should be told apart, so one type firing shouldn't silently suppress the
// other.
static LAST_EEG_SOS_DISPATCH: AtomicU64 = AtomicU64::new(0);

/// BUG-18 follow-up (this pass): Python's SOS client and caregiver webhook were unified on
/// EMERGENCY_CONTACT_NUMBER, with TWILIO_TO_NUMBER kept as a legacy alias — but both Rust-side
/// Twilio dispatchers (guardian_angel's SOS and the EEG P300-panic listener) still read
/// TWILIO_TO_NUMBER exclusively, unaware EMERGENCY_CONTACT_NUMBER exists. A caregiver who set only
/// the newer variable would get three of four dispatchers correctly, and silently no SMS at all
/// from these two. Same fallback order as the Python side, so one variable now governs all four.
fn emergency_contact_number() -> String {
    let primary = std::env::var("EMERGENCY_CONTACT_NUMBER").unwrap_or_default();
    if !primary.is_empty() {
        primary
    } else {
        std::env::var("TWILIO_TO_NUMBER").unwrap_or_default()
    }
}

/// Shared emergency dispatch for both SOS trigger paths (confidence-critical Guardian Angel and
/// EEG P300 neural panic).
///
/// BUG-72 fix: the EEG path used to build its own one-off `client.post(...).send().await` with
/// the result thrown away via `let _ =` — no retry, no local-audio fallback, and no log line on
/// failure at all. That made the single most safety-critical trigger in the system (a raw neural
/// panic spike, meant to bypass every other agent) the *least* reliable of the two: if that one
/// POST failed, the user got no SMS and no local cue, and nothing in the log said so. It now
/// shares the same 3-retry-then-local-UDP-fallback path Guardian Angel already had, so both
/// triggers fail the same (loud, recoverable) way instead of drifting apart.
fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff: u8 = 0;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn verify_udp_auth<'a>(msg: &'a str, secret: &str) -> Option<&'a str> {
    let rest = msg.strip_prefix("AUTH ")?;
    let (token, payload) = rest.split_once('|')?;
    if constant_time_eq(token.as_bytes(), secret.as_bytes()) {
        Some(payload)
    } else {
        None
    }
}

fn env_u16(name: &str, default: u16) -> u16 {
    std::env::var(name)
        .ok()
        .and_then(|v| v.trim().parse::<u16>().ok())
        .filter(|p| *p > 0)
        .unwrap_or(default)
}

fn user_id() -> String {
    std::env::var("USER_ID")
        .ok()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| "BLIND_USER_001".to_string())
}

fn twilio_config() -> Option<(String, String, String, String)> {
    let sid = std::env::var("TWILIO_ACCOUNT_SID").unwrap_or_default();
    let token = std::env::var("TWILIO_AUTH_TOKEN").unwrap_or_default();
    let from = std::env::var("TWILIO_FROM_NUMBER").unwrap_or_default();
    let to = emergency_contact_number();
    if !sid.is_empty() && !token.is_empty() && !from.is_empty() && !to.is_empty() {
        Some((sid, token, from, to))
    } else {
        None
    }
}

async fn dispatch_sos_webhook(
    alert_type: &'static str,
    sms_body: String,
    fallback_json: serde_json::Value,
) {
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(5))
        .build()
        .unwrap_or_else(|_| reqwest::Client::new());
    let twilio = twilio_config();
    let dashboard_api_key = std::env::var("DASHBOARD_API_KEY").unwrap_or_default();
    let webhook_url = std::env::var("RUST_SOS_WEBHOOK_URL")
        .unwrap_or_else(|_| "http://127.0.0.1:8000/api/emergency_dispatch".to_string());
    let ipc_secret = std::env::var("IPC_SECRET").unwrap_or_default();
    let orchestrator_udp_port = env_u16("ORCHESTRATOR_UDP_PORT", 5558);

    let mut retries = 3;
    let mut success = false;

    while retries > 0 && !success {
        let res = if let Some((ref account_sid, ref auth_token, ref from_num, ref to_num)) = twilio
        {
            let url = format!(
                "https://api.twilio.com/2010-04-01/Accounts/{}/Messages.json",
                account_sid
            );
            client
                .post(&url)
                .basic_auth(account_sid, Some(auth_token))
                .form(&[
                    ("To", to_num.clone()),
                    ("From", from_num.clone()),
                    ("Body", sms_body.clone()),
                ])
                .send()
                .await
        } else {
            let mut req = client.post(&webhook_url).json(&fallback_json);
            if !dashboard_api_key.is_empty() {
                req = req.bearer_auth(&dashboard_api_key);
            }
            req.send().await
        };

        match res {
            Ok(resp) if resp.status().is_success() => {
                println!(
                    "[Rust-SOS] {} webhook dispatched successfully (HTTP {}).",
                    alert_type,
                    resp.status()
                );
                success = true;
            }
            Ok(resp) => {
                let code = resp.status();
                println!(
                    "[Rust-SOS] {} webhook rejected with HTTP {}. Retries left: {}",
                    alert_type,
                    code,
                    retries - 1
                );
                retries -= 1;
                if retries > 0 {
                    tokio::time::sleep(tokio::time::Duration::from_secs(2)).await;
                }
            }
            Err(e) => {
                println!(
                    "[Rust-SOS] {} webhook dispatch failed: {}. Retries left: {}",
                    alert_type,
                    e,
                    retries - 1
                );
                retries -= 1;
                if retries > 0 {
                    tokio::time::sleep(tokio::time::Duration::from_secs(2)).await;
                }
            }
        }
    }

    if !success {
        println!(
            "[Rust-SOS] ALL {} WEBHOOK RETRIES FAILED. FALLING BACK TO LOCAL AUDIO CUE.",
            alert_type
        );
        if let Ok(socket) = tokio::net::UdpSocket::bind("127.0.0.1:0").await {
            let json_payload = serde_json::json!({
                "type": "local_sos",
                "reason": "network_failure",
                "alert_type": alert_type,
            });
            let payload = format!("AUTH {}|{}", ipc_secret, json_payload);
            let target = format!("127.0.0.1:{}", orchestrator_udp_port);
            let _ = socket.send_to(payload.as_bytes(), target).await;
        }
    }
}

// Subsystem 1: Core Process Reliability & Fallbacks

pub struct TelemetryState {
    pub has_telemetry: bool,
    pub battery: f32,
    pub thermal: f32,
    pub thermal_status: u8,
    pub confidence: f32,
    pub variance: f32,
    pub ambient_light: f32,
    pub has_ambient_light: bool,
    pub motion_state: String,
    pub has_variance: bool,
    pub last_quant_mode: String,
}

const MAX_IPC_LINE_BYTES: usize = 65_536;

async fn read_bounded_line<R: tokio::io::AsyncBufRead + Unpin>(
    reader: &mut R,
    buf: &mut Vec<u8>,
    max_bytes: usize,
) -> std::io::Result<usize> {
    buf.clear();
    let mut total = 0usize;
    loop {
        let available = reader.fill_buf().await?;
        if available.is_empty() {
            return Ok(total);
        }
        let nl = available.iter().position(|&b| b == b'\n');
        let take = nl.map(|i| i + 1).unwrap_or(available.len());
        if total + take > max_bytes {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidData,
                "IPC line exceeded max allowed size",
            ));
        }
        buf.extend_from_slice(&available[..take]);
        reader.consume(take);
        total += take;
        if nl.is_some() {
            return Ok(total);
        }
    }
}

// Feature 105: Inter-Process Heartbeat Monitor & Telemetry Watchdog
async fn heartbeat_monitor(
    xai_buffer: Arc<Mutex<XAIBuffer>>,
    state: Arc<Mutex<TelemetryState>>,
    secret: String,
    port: u16,
) {
    let bind_addr = format!("127.0.0.1:{}", port);
    println!(
        "[Rust] Guardian Daemon Online. Binding TCP Socket for IPC Heartbeat on {}...",
        bind_addr
    );
    let mut bound: Option<TcpListener> = None;
    for attempt in 1..=5 {
        match TcpListener::bind(&bind_addr).await {
            Ok(l) => {
                bound = Some(l);
                break;
            }
            Err(e) => {
                println!(
                    "[Rust-CRITICAL] Bind attempt {}/5 for {} failed: {}. Retrying in 2s...",
                    attempt, bind_addr, e
                );
                sleep(Duration::from_secs(2)).await;
            }
        }
    }
    let listener = match bound {
        Some(l) => l,
        None => {
            eprintln!("[Rust-CRITICAL] Could not bind {} after 5 attempts. Refusing to run and look healthy while doing nothing.", bind_addr);
            std::process::exit(1);
        }
    };
    {
        println!("[Rust] TCP Heartbeat listener bound successfully.");
        loop {
            match listener.accept().await {
                Ok((mut socket, addr)) => {
                    println!("[Rust-IPC] Connection accepted from {}", addr);
                    let xai_clone = Arc::clone(&xai_buffer);
                    let state = Arc::clone(&state);
                    let expected_auth = format!("AUTH {}", secret);

                    tokio::spawn(async move {
                        let (read_half, mut write_half) = socket.split();
                        let mut reader = tokio::io::BufReader::new(read_half);
                        let mut raw_line = Vec::with_capacity(1024);

                        match tokio::time::timeout(
                            Duration::from_secs(5),
                            read_bounded_line(&mut reader, &mut raw_line, MAX_IPC_LINE_BYTES),
                        )
                        .await
                        {
                            Ok(Ok(n)) if n > 0 => {
                                let auth_line = match std::str::from_utf8(&raw_line) {
                                    Ok(s) => s.trim_end(),
                                    Err(_) => {
                                        println!(
                                            "[Rust-IPC] Non-UTF8 auth line from {}. Rejecting.",
                                            addr
                                        );
                                        return;
                                    }
                                };
                                if !constant_time_eq(auth_line.as_bytes(), expected_auth.as_bytes())
                                {
                                    println!("[Rust-IPC] Authentication failed from {}. Rejecting connection.", addr);
                                    return;
                                }
                            }
                            _ => {
                                println!(
                                    "[Rust-IPC] Authentication timeout or invalid payload from {}.",
                                    addr
                                );
                                return;
                            }
                        }
                        println!("[Rust-IPC] {} authenticated.", addr);

                        loop {
                            match tokio::time::timeout(
                                Duration::from_secs(10),
                                read_bounded_line(&mut reader, &mut raw_line, MAX_IPC_LINE_BYTES),
                            )
                            .await
                            {
                                Ok(Ok(n)) if n > 0 => {
                                    let msg_str = match std::str::from_utf8(&raw_line) {
                                        Ok(s) => s.trim(),
                                        Err(_) => continue,
                                    };
                                    if msg_str.is_empty() {
                                        continue;
                                    }
                                    if let Ok(json) =
                                        serde_json::from_str::<serde_json::Value>(msg_str)
                                    {
                                        let mut action_response = "ACTION: OK\n".to_string();

                                        let privacy_mode = match json.get("privacy_mode") {
                                            Some(serde_json::Value::Bool(b)) => *b,
                                            _ => false,
                                        };

                                        let (
                                            confidence,
                                            thermal,
                                            thermal_status,
                                            battery,
                                            should_log_quant,
                                        ) = {
                                            let mut s = state.lock().await;
                                            s.has_telemetry = true;
                                            if let Some(v) = json
                                                .get("ai_confidence")
                                                .or_else(|| json.get("confidence_score"))
                                                .and_then(|v| v.as_f64())
                                                .filter(|v| {
                                                    v.is_finite() && (0.0..=1.0).contains(v)
                                                })
                                            {
                                                s.confidence = v as f32;
                                            }
                                            if let Some(v) = json
                                                .get("thermal")
                                                .or_else(|| json.get("cpu_temp_c"))
                                                .and_then(|v| v.as_f64())
                                                .filter(|v| {
                                                    v.is_finite() && (-20.0..=150.0).contains(v)
                                                })
                                            {
                                                s.thermal = v as f32;
                                            }
                                            if let Some(v) = json
                                                .get("thermal_status")
                                                .and_then(|v| v.as_u64())
                                                .filter(|v| *v <= 6)
                                            {
                                                s.thermal_status = v as u8;
                                            }
                                            if let Some(v) =
                                                json.get("battery").and_then(|v| v.as_f64()).filter(
                                                    |v| v.is_finite() && (0.0..=100.0).contains(v),
                                                )
                                            {
                                                s.battery = v as f32;
                                            }
                                            if let Some(v) = json
                                                .get("variance")
                                                .and_then(|v| v.as_f64())
                                                .filter(|v| v.is_finite() && *v >= 0.0)
                                            {
                                                s.variance = v as f32;
                                                s.has_variance = true;
                                            }
                                            if let Some(v) = json
                                                .get("ambient_light")
                                                .and_then(|v| v.as_f64())
                                                .filter(|v| v.is_finite() && *v >= 0.0)
                                            {
                                                s.ambient_light = v as f32;
                                                s.has_ambient_light = true;
                                            }
                                            if let Some(v) =
                                                json.get("motion_state").and_then(|v| v.as_str())
                                            {
                                                s.motion_state = v.to_string();
                                            }
                                            let low_batt =
                                                s.battery < crate::energy::LOW_BATTERY_QUANTIZE_PCT;
                                            let edge = low_batt && s.last_quant_mode != "INT8";
                                            s.last_quant_mode = if low_batt {
                                                "INT8".to_string()
                                            } else {
                                                "FP16".to_string()
                                            };
                                            (
                                                s.confidence as f64,
                                                s.thermal as f64,
                                                s.thermal_status,
                                                s.battery as f64,
                                                edge,
                                            )
                                        };

                                        if let (Some(prev_pos), Some(curr_pos), Some(dt)) = (
                                            json.get("prev_pos_m").and_then(|v| v.as_f64()),
                                            json.get("curr_pos_m").and_then(|v| v.as_f64()),
                                            json.get("dt_s").and_then(|v| v.as_f64()),
                                        ) {
                                            if dt.is_finite()
                                                && dt > 0.0
                                                && !crate::sanity::vet_yolo_inference(
                                                    prev_pos as f32,
                                                    curr_pos as f32,
                                                    dt as f32,
                                                )
                                            {
                                                println!("[Rust-SANITY] Hallucination veto applied — ignoring this telemetry frame.");
                                                let _ = write_half
                                                    .write_all(
                                                        "ACTION: VETO_HALLUCINATION\n".as_bytes(),
                                                    )
                                                    .await;
                                                continue;
                                            }
                                        }

                                        if should_log_quant {
                                            let quant_mode = crate::energy::manage_quantization(
                                                battery as f32,
                                                Arc::clone(&xai_clone),
                                            )
                                            .await;
                                            if quant_mode == "INT8" {
                                                println!("[Rust-ENERGY] Battery low ({}%). Triggered INT8 quantization.", battery);
                                                action_response = "ACTION: THROTTLE\n".to_string();
                                            }
                                        } else if battery
                                            < crate::energy::LOW_BATTERY_QUANTIZE_PCT as f64
                                        {
                                            action_response = "ACTION: THROTTLE\n".to_string();
                                        }

                                        // Safety-critical SOS / thermal throttle must NOT be suppressed by privacy mode.
                                        if confidence < 0.30 {
                                            println!("[Rust-SOS] Confidence critical ({}). Sending SOS_DISPATCH", confidence);
                                            action_response = "ACTION: SOS_DISPATCH\n".to_string();
                                        } else if thermal >= 85.0 || thermal_status >= 3 {
                                            println!("[Rust-WARNING] Thermal overload ({}C, status={}). Sending THROTTLE", thermal, thermal_status);
                                            action_response = "ACTION: THROTTLE\n".to_string();
                                        } else if privacy_mode {
                                            println!("[Rust-PRIVACY] Governance locked. Sending PRIVACY_LOCKDOWN");
                                            action_response =
                                                "ACTION: PRIVACY_LOCKDOWN\n".to_string();
                                        }

                                        let hazard_type = json
                                            .get("hazard_type")
                                            .and_then(|v| v.as_str())
                                            .unwrap_or("");
                                        if hazard_type.starts_with("Negative Obstacle") {
                                            match (
                                                json.get("latitude")
                                                    .and_then(|v| v.as_f64())
                                                    .filter(|v| {
                                                        v.is_finite() && (-90.0..=90.0).contains(v)
                                                    }),
                                                json.get("longitude")
                                                    .and_then(|v| v.as_f64())
                                                    .filter(|v| {
                                                        v.is_finite()
                                                            && (-180.0..=180.0).contains(v)
                                                    }),
                                            ) {
                                                (Some(lat), Some(lon)) => {
                                                    println!("[Rust-CIVIC] Negative obstacle detected. Logging to civic report.");
                                                    let _ = crate::telemetry::log_broken_sidewalk(
                                                        lat, lon,
                                                    )
                                                    .await;
                                                }
                                                _ => {
                                                    println!("[Rust-CIVIC] Negative obstacle detected but no GPS fix available; skipping civic report rather than filing a fake location.");
                                                }
                                            }
                                        }

                                        if let Err(e) =
                                            write_half.write_all(action_response.as_bytes()).await
                                        {
                                            println!("[Rust-IPC] Write failed: {}", e);
                                            break;
                                        }
                                    }
                                }
                                Ok(Ok(_)) => {
                                    break;
                                }
                                Ok(Err(e)) => {
                                    println!("[Rust-IPC] Read error from {}: {}", addr, e);
                                    break;
                                }
                                Err(_) => {
                                    println!("[Rust-CRITICAL] Process stall detected! Timeout waiting for heartbeat.");
                                    break;
                                }
                            }
                        }
                    });
                }
                Err(e) => println!("[Rust-IPC] Failed to accept connection: {}", e),
            }
        }
    }
}

// Feature 7: Neural Interface P300 Hooks (authenticated with AUTH <IPC_SECRET>|<payload>)
async fn muse_eeg_listener(secret: String, port: u16) {
    let bind_addr = format!("127.0.0.1:{}", port);
    println!(
        "[Rust-EEG] Starting authenticated Muse EEG Neural Interface Listener on UDP {}...",
        bind_addr
    );
    match tokio::net::UdpSocket::bind(&bind_addr).await {
        Ok(socket) => {
            let mut buf = [0u8; 2048];
            loop {
                if let Ok((len, addr)) = socket.recv_from(&mut buf).await {
                    if let Ok(msg) = std::str::from_utf8(&buf[..len]) {
                        let Some(payload) = verify_udp_auth(msg, &secret) else {
                            println!(
                                "[Rust-EEG] Dropped unauthenticated UDP packet from {}.",
                                addr
                            );
                            continue;
                        };
                        if payload.contains("P300_PANIC_SPIKE") {
                            let now = std::time::SystemTime::now()
                                .duration_since(std::time::UNIX_EPOCH)
                                .unwrap_or_default()
                                .as_secs();
                            let last = LAST_EEG_SOS_DISPATCH.load(Ordering::Relaxed);
                            if now.saturating_sub(last) < 60 && last != 0 {
                                println!("[Rust-EEG] Panic spike detected, but SOS recently dispatched for this. Suppressing duplicate webhook.");
                            } else {
                                LAST_EEG_SOS_DISPATCH.store(now, Ordering::Relaxed);
                                println!("[Rust-CRITICAL] Neural Panic Spike Detected! Bypassing agents to trigger SOS.");
                                let uid = user_id();
                                tokio::spawn(dispatch_sos_webhook(
                                    "NEURAL_PANIC_P300",
                                    "EMERGENCY SOS: BlindAssistant User in distress! Type: NEURAL_PANIC_P300".to_string(),
                                    serde_json::json!({
                                        "alert_type": "NEURAL_PANIC_P300",
                                        "confidence_score": 0.0,
                                        "user_id": uid
                                    }),
                                ));
                            }
                        }
                    }
                }
            }
        }
        Err(e) => println!("[Rust-EEG] Failed to bind EEG listener: {}", e),
    }
}

// Feature 110: System Latency Watchdog
async fn latency_watchdog(
    thermal_load: f32,
    thermal_status: u8,
    xai_buffer: Arc<Mutex<XAIBuffer>>,
) {
    if thermal_load >= 85.0 || thermal_status >= 3 {
        println!(
            "[Rust-WARNING] Thermal Overload ({}C, status={}). Throttling C++ Camera Resolution.",
            thermal_load, thermal_status
        );
        xai_buffer.lock().await.log_decision(DecisionLog {
            timestamp: std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs(),
            subsystem: "LatencyWatchdog".to_string(),
            action: "Throttle Camera Resolution".to_string(),
            reason: format!(
                "Thermal load exceeded safety limit ({}C, status={})",
                thermal_load, thermal_status
            ),
        });
    }
}

// Feature 107: Guardian Angel Protocol
async fn guardian_angel(confidence: f32) {
    if confidence < 0.30 {
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();
        let last = LAST_SOS_DISPATCH.load(Ordering::Relaxed);
        if now.saturating_sub(last) < 60 && last != 0 {
            println!("[Rust-SOS] Confidence critical ({}%), but SOS recently dispatched. Suppressing duplicate webhook.", confidence * 100.0);
            return;
        }
        LAST_SOS_DISPATCH.store(now, Ordering::Relaxed);

        println!(
            "[Rust-SOS] System Confidence critically low ({}%). Triggering webhook to human guide.",
            confidence
        );
        let uid = user_id();
        tokio::spawn(dispatch_sos_webhook(
            "AI_CONFIDENCE_CRITICAL",
            format!(
                "EMERGENCY SOS: BlindAssistant User in distress! Confidence critical: {:.1}%",
                confidence * 100.0
            ),
            serde_json::json!({
                "alert_type": "AI_CONFIDENCE_CRITICAL",
                "confidence_score": confidence,
                "ai_confidence": confidence,
                "user_id": uid
            }),
        ));
    }
}

#[tokio::main]
async fn main() {
    println!("=== BLIND System Safety & Governance (Rust) ===");

    // SEC-05 hardening: the IPC_SECRET check used to live inside the per-connection spawned task,
    // so a misconfigured daemon started cleanly, printed "listener bound successfully", and then
    // panicked one task at a time as clients connected. The operator saw a healthy-looking
    // governance process that silently refused every heartbeat. Validate once, up front, and refuse
    // to start — matching main.py's SEC-01 behaviour so both ends fail identically and loudly.
    let ipc_secret = match std::env::var("IPC_SECRET") {
        Ok(s) if !s.is_empty() && s != "default_secret" => s,
        _ => {
            eprintln!("CRITICAL: IPC_SECRET environment variable is missing or insecure. Refusing to start.");
            std::process::exit(1);
        }
    };
    if twilio_config().is_none()
        && std::env::var("DASHBOARD_API_KEY")
            .unwrap_or_default()
            .is_empty()
    {
        eprintln!("[Rust-WARN] Neither complete Twilio credentials (SID/AUTH_TOKEN/FROM/EMERGENCY_CONTACT_NUMBER) nor DASHBOARD_API_KEY is set. SOS webhooks will fail and fall back to local UDP audio cue.");
    }
    let ipc_port = env_u16("RUST_IPC_PORT", 9000);
    let eeg_port = env_u16("EEG_UDP_PORT", 5559);

    let xai_buffer = Arc::new(Mutex::new(XAIBuffer::new(10)));
    let xai_buffer_clone = Arc::clone(&xai_buffer);

    let telemetry_state = Arc::new(Mutex::new(TelemetryState {
        has_telemetry: false,
        battery: 0.0,
        thermal: 0.0,
        thermal_status: 0,
        confidence: 1.0,
        variance: 0.0,
        ambient_light: 0.0,
        has_ambient_light: false,
        motion_state: String::from("unknown"),
        has_variance: false,
        last_quant_mode: String::from("FP16"),
    }));
    let telemetry_state_clone = Arc::clone(&telemetry_state);

    tokio::spawn(heartbeat_monitor(
        xai_buffer_clone,
        telemetry_state_clone,
        ipc_secret.clone(),
        ipc_port,
    ));
    tokio::spawn(muse_eeg_listener(ipc_secret, eeg_port));
    tokio::spawn(telemetry::start_braille_gatt_server());

    let blackbox = Arc::new(Mutex::new(BlackBox::new(10, 1)));
    let mut variance_history: Vec<f32> = Vec::new();
    let mut light_history: Vec<f32> = Vec::new();
    let mut last_crash_dump_ts: u64 = 0;

    loop {
        println!("\n[Rust-POLL] Checking system health...");

        let current_state = {
            let s = telemetry_state.lock().await;
            (
                s.has_telemetry,
                s.battery,
                s.thermal,
                s.thermal_status,
                s.confidence,
                s.variance,
                s.ambient_light,
                s.has_ambient_light,
                s.motion_state.clone(),
                s.has_variance,
            )
        };
        let (
            has_telemetry,
            current_battery,
            current_thermal,
            current_thermal_status,
            current_confidence,
            current_variance,
            current_light,
            has_ambient_light,
            current_motion,
            have_variance,
        ) = current_state;

        if !has_telemetry {
            println!("[Rust-POLL] Waiting for first authenticated heartbeat from orchestrator...");
            sleep(Duration::from_secs(5)).await;
            continue;
        }

        if have_variance {
            println!(
                "[Rust-POLL] Motion state: {} (accel variance {:.4})",
                current_motion, current_variance
            );
            if variance_history.len() >= 5 {
                variance_history.remove(0);
            }
            variance_history.push(current_variance);
        } else {
            println!("[Rust-POLL] Motion state: no accelerometer reading received yet — energy management stays awake.");
        }

        let xai = Arc::clone(&xai_buffer);

        latency_watchdog(current_thermal, current_thermal_status, Arc::clone(&xai)).await;
        guardian_angel(current_confidence).await;

        {
            let mut bb = blackbox.lock().await;
            let now_ts = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs();
            bb.log_telemetry(TelemetryFrame {
                timestamp: now_ts,
                camera_fps: 0,
                active_threats: if current_confidence < 0.5 { 1 } else { 0 },
                user_speed_ms: 0.0,
                battery_level: current_battery as u8,
            });
            if current_confidence < 0.30 && now_ts.saturating_sub(last_crash_dump_ts) >= 60 {
                last_crash_dump_ts = now_ts;
                let _ = bb.trigger_crash_dump("CONFIDENCE_CRITICAL").await;
            }
        }

        if has_ambient_light {
            if sanity::detect_ood_shift(&light_history, current_light) {
                println!("[Rust-GOVERNANCE] Throttling systems due to OOD shift (ambient light).");
            }
            if light_history.len() >= 5 {
                light_history.remove(0);
            }
            light_history.push(current_light);
        }

        let cam1 = current_confidence > 0.5;
        let cam2 = current_confidence > 0.6;
        let cam3 = false;
        if sanity::arbitrate_camera_swarm(cam1, cam2, cam3) {
            println!(
                "[Rust-BFT] (single-camera placeholder — not an independent multi-camera vote yet)"
            );
        }

        // Quantization transitions are edge-triggered on the heartbeat path to avoid flooding XAI logs.
        let _should_sleep_yolo =
            energy::manage_yolo_sleep_state(&variance_history, Arc::clone(&xai)).await;

        sleep(Duration::from_secs(5)).await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn test_latency_watchdog_trigger() {
        let xai_buffer = Arc::new(Mutex::new(XAIBuffer::new(10)));
        // Should trigger logging on >=85C hardware temperature
        latency_watchdog(90.0, 0, Arc::clone(&xai_buffer)).await;
        // Should also trigger on Android PowerManager SEVERE/CRITICAL thermal_status >= 3
        latency_watchdog(42.0, 3, Arc::clone(&xai_buffer)).await;
        // Should NOT trigger on normal temperature and status
        latency_watchdog(42.0, 1, Arc::clone(&xai_buffer)).await;

        let lock = xai_buffer.lock().await;
        assert_eq!(lock.logs.len(), 2);
        assert_eq!(lock.logs[0].action, "Throttle Camera Resolution");
        assert_eq!(lock.logs[1].action, "Throttle Camera Resolution");
    }

    #[tokio::test]
    async fn test_udp_auth_and_sanity() {
        assert_eq!(
            verify_udp_auth("AUTH secret123|P300_PANIC_SPIKE", "secret123"),
            Some("P300_PANIC_SPIKE")
        );
        assert_eq!(verify_udp_auth("P300_PANIC_SPIKE", "secret123"), None);
        assert_eq!(
            verify_udp_auth("AUTH wrong|P300_PANIC_SPIKE", "secret123"),
            None
        );
        assert!(crate::sanity::vet_yolo_inference(1.0, 2.0, 0.5));
        assert!(!crate::sanity::vet_yolo_inference(1.0, f32::NAN, 0.5));
        assert!(!crate::sanity::vet_yolo_inference(1.0, 2.0, 0.0));
    }

    #[tokio::test]
    async fn test_guardian_angel_trigger() {
        // Ensures dedup/saturating_sub runs without panicking across threshold crossings
        LAST_SOS_DISPATCH.store(u64::MAX, Ordering::Relaxed);
        guardian_angel(0.20).await;
        LAST_SOS_DISPATCH.store(0, Ordering::Relaxed);
        guardian_angel(0.95).await;
    }
}
