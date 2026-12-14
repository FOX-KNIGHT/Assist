pub mod telemetry;
pub mod sanity;
pub mod privacy;
pub mod energy;
pub mod blackbox;
pub mod xai;

use std::time::Duration;
use tokio::time::sleep;
use tokio::net::TcpListener;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt};
use std::sync::Arc;
use tokio::sync::Mutex;
use blackbox::{BlackBox, TelemetryFrame};

use xai::{XAIBuffer, DecisionLog};
use std::sync::atomic::{AtomicU64, Ordering};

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
async fn dispatch_sos_webhook(alert_type: &'static str, sms_body: String, fallback_json: serde_json::Value) {
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(5))
        .build()
        .unwrap_or_else(|_| reqwest::Client::new());
    let account_sid = std::env::var("TWILIO_ACCOUNT_SID").unwrap_or_default();
    let auth_token = std::env::var("TWILIO_AUTH_TOKEN").unwrap_or_default();
    let dashboard_api_key = std::env::var("DASHBOARD_API_KEY").unwrap_or_default();
    let webhook_url = std::env::var("RUST_SOS_WEBHOOK_URL")
        .unwrap_or_else(|_| "http://127.0.0.1:8000/api/emergency_dispatch".to_string());

    let mut retries = 3;
    let mut success = false;

    while retries > 0 && !success {
        let res = if !account_sid.is_empty() {
            let url = format!("https://api.twilio.com/2010-04-01/Accounts/{}/Messages.json", account_sid);
            client.post(&url)
                .basic_auth(&account_sid, Some(&auth_token))
                .form(&[
                    ("To", emergency_contact_number()),
                    ("From", std::env::var("TWILIO_FROM_NUMBER").unwrap_or_default()),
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
                println!("[Rust-SOS] {} webhook dispatched successfully (HTTP {}).", alert_type, resp.status());
                success = true;
            }
            Ok(resp) => {
                let code = resp.status();
                println!("[Rust-SOS] {} webhook rejected with HTTP {}. Retries left: {}", alert_type, code, retries - 1);
                retries -= 1;
                if retries > 0 {
                    tokio::time::sleep(tokio::time::Duration::from_secs(2)).await;
                }
            }
            Err(e) => {
                println!("[Rust-SOS] {} webhook dispatch failed: {}. Retries left: {}", alert_type, e, retries - 1);
                retries -= 1;
                if retries > 0 {
                    tokio::time::sleep(tokio::time::Duration::from_secs(2)).await;
                }
            }
        }
    }

    if !success {
        println!("[Rust-SOS] ALL {} WEBHOOK RETRIES FAILED. FALLING BACK TO LOCAL AUDIO CUE.", alert_type);
        if let Ok(socket) = tokio::net::UdpSocket::bind("127.0.0.1:0").await {
            let payload = format!(
                "{{\"type\": \"local_sos\", \"reason\": \"network_failure\", \"alert_type\": \"{}\"}}",
                alert_type
            );
            let _ = socket.send_to(payload.as_bytes(), "127.0.0.1:5558").await;
        }
    }
}

// Subsystem 1: Core Process Reliability & Fallbacks

pub struct TelemetryState {
    pub battery: f32,
    pub thermal: f32,
    pub thermal_status: u8,
    pub confidence: f32,
    pub variance: f32,
    pub ambient_light: f32,
    /// MOTION-01. The classified activity from `python_engine/motion_state.py`: one of
    /// `walking`, `moving`, `stopping`, `standing`, `sitting`, `unknown`.
    ///
    /// Held as the label rather than re-derived from `variance` here on purpose. Rust sees a
    /// single scalar; the classifier that produced this label saw the 200 Hz sample stream, the
    /// gait cadence and the barometer. Two tiers independently deciding what "stationary" means
    /// from different amounts of evidence is how they end up disagreeing in the black box, which
    /// is the one place a post-incident reader needs them to agree.
    pub motion_state: String,
    /// MOTION-02. Whether `variance` above has ever been set from a real heartbeat field.
    ///
    /// Emptying `variance_history`'s fabricated seed was only half the fix: the poll loop pushes
    /// `TelemetryState.variance` on every cycle, and that field's constructor default is 0.05 —
    /// the same fabricated "sitting" value, one indirection further away. Without this flag the
    /// window refills with invented readings within one poll of being emptied, and the energy
    /// manager goes back to asserting the user is sitting before a single accelerometer sample
    /// has crossed the wire.
    ///
    /// A bool rather than `Option<f32>` on the field itself because every other reader of
    /// `variance` (and there is only the one) wants a number, not an unwrap; this keeps the
    /// "have we heard anything yet" question in one place instead of at each use.
    pub has_variance: bool,
}

// Feature 105: Inter-Process Heartbeat Monitor & Telemetry Watchdog
async fn heartbeat_monitor(xai_buffer: Arc<Mutex<XAIBuffer>>, state: Arc<Mutex<TelemetryState>>) {
    println!("[Rust] Guardian Daemon Online. Binding TCP Socket for IPC Heartbeat on 127.0.0.1:9000...");
    // BUG-71 fix: a bind failure used to log one line and let this task quietly end while
    // main()'s 5-second poll loop kept right on running and printing "[Rust-POLL] Checking
    // system health..." forever — the process stayed up and looked alive, it just never
    // listened for a heartbeat again. That's the same "healthy-looking process, silently
    // useless" shape SEC-05 already fixed for a missing IPC_SECRET, so it gets the same
    // medicine here: retry briefly (the previous process may still be releasing the port on a
    // fast restart), then refuse to keep running rather than masquerade as a working daemon.
    let mut bound: Option<TcpListener> = None;
    for attempt in 1..=5 {
        match TcpListener::bind("127.0.0.1:9000").await {
            Ok(l) => { bound = Some(l); break; }
            Err(e) => {
                println!("[Rust-CRITICAL] Bind attempt {}/5 for 127.0.0.1:9000 failed: {}. Retrying in 2s...", attempt, e);
                sleep(Duration::from_secs(2)).await;
            }
        }
    }
    let listener = match bound {
        Some(l) => l,
        None => {
            eprintln!("[Rust-CRITICAL] Could not bind 127.0.0.1:9000 after 5 attempts. This daemon cannot receive heartbeats or dispatch safety actions from this state. Refusing to run and look healthy while doing nothing.");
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
                        
                        tokio::spawn(async move {
                            // BUG-30 fix: the old loop did a raw socket.read() into a 2048-byte
                            // buffer and fed the result straight to serde_json. TCP is a byte
                            // stream, not a message stream: at 30 fps two heartbeats routinely
                            // arrive coalesced in one read as `{...}\n{...}\n`, which is not valid
                            // JSON. from_str failed, the `if let Ok` fell through, and NO reply was
                            // written — so Python's reader.readline() timed out and every
                            // PRIVACY_LOCKDOWN / SOS_DISPATCH / THROTTLE action in that batch was
                            // lost. A single oversized frame would likewise be split and dropped.
                            // Python already terminates each packet with '\n', so read
                            // line-by-line and parse one message at a time.
                            let (read_half, mut write_half) = socket.split();
                            let mut reader = tokio::io::BufReader::new(read_half);
                            let mut line = String::new();

                            // Q-10: Authenticate connection
                            let secret = std::env::var("IPC_SECRET")
                                .unwrap_or_else(|_| panic!("CRITICAL: IPC_SECRET environment variable is missing or insecure."));
                            if secret == "default_secret" {
                                panic!("CRITICAL: IPC_SECRET environment variable is missing or insecure.");
                            }
                            let expected_auth = format!("AUTH {}", secret);
                            match tokio::time::timeout(Duration::from_secs(5), reader.read_line(&mut line)).await {
                                Ok(Ok(n)) if n > 0 => {
                                    if line.trim_end() != expected_auth {
                                        println!("[Rust-IPC] Authentication failed from {}. Rejecting connection.", addr);
                                        return;
                                    }
                                }
                                _ => {
                                    println!("[Rust-IPC] Authentication timeout from {}.", addr);
                                    return;
                                }
                            }
                            println!("[Rust-IPC] {} authenticated.", addr);

                            loop {
                                line.clear();
                                match tokio::time::timeout(Duration::from_secs(10), reader.read_line(&mut line)).await {
                                    Ok(Ok(n)) if n > 0 => {
                                        let msg_str = line.trim();
                                        if msg_str.is_empty() { continue; }
                                        if let Ok(json) = serde_json::from_str::<serde_json::Value>(msg_str) {
                                            let mut action_response = "ACTION: OK\n".to_string();
                                            
                                            let privacy_mode = match json.get("privacy_mode") {
                                                Some(serde_json::Value::Bool(b)) => *b,
                                                _ => false,
                                            };

                                            let (confidence, thermal, thermal_status, battery, _variance) = {
                                                let mut s = state.lock().await;
                                                if let Some(v) = json.get("ai_confidence")
                                                    .or_else(|| json.get("confidence_score"))
                                                    .and_then(|v| v.as_f64())
                                                    .filter(|v| v.is_finite() && (0.0..=1.0).contains(v))
                                                {
                                                    s.confidence = v as f32;
                                                }
                                                if let Some(v) = json.get("thermal")
                                                    .or_else(|| json.get("cpu_temp_c"))
                                                    .and_then(|v| v.as_f64())
                                                    .filter(|v| v.is_finite() && (-20.0..=150.0).contains(v))
                                                {
                                                    s.thermal = v as f32;
                                                }
                                                if let Some(v) = json.get("thermal_status")
                                                    .and_then(|v| v.as_u64())
                                                    .filter(|v| *v <= 6)
                                                {
                                                    s.thermal_status = v as u8;
                                                }
                                                if let Some(v) = json.get("battery")
                                                    .and_then(|v| v.as_f64())
                                                    .filter(|v| v.is_finite() && (0.0..=100.0).contains(v))
                                                {
                                                    s.battery = v as f32;
                                                }
                                                if let Some(v) = json.get("variance")
                                                    .and_then(|v| v.as_f64())
                                                    .filter(|v| v.is_finite() && *v >= 0.0)
                                                {
                                                    s.variance = v as f32;
                                                    s.has_variance = true;
                                                }
                                                if let Some(v) = json.get("ambient_light")
                                                    .and_then(|v| v.as_f64())
                                                    .filter(|v| v.is_finite() && *v >= 0.0)
                                                {
                                                    s.ambient_light = v as f32;
                                                }
                                                if let Some(v) = json.get("motion_state").and_then(|v| v.as_str()) {
                                                    s.motion_state = v.to_string();
                                                }
                                                (s.confidence as f64, s.thermal as f64, s.thermal_status, s.battery as f64, s.variance as f64)
                                            };
                                            
                                            // GAP-3 fix: Wire sanity::vet_yolo_inference.
                                            // Validate object position delta if telemetry includes
                                            // previous and current positions (teleportation detection).
                                            if let (Some(prev_pos), Some(curr_pos), Some(dt)) = (
                                                json.get("prev_pos_m").and_then(|v| v.as_f64()),
                                                json.get("curr_pos_m").and_then(|v| v.as_f64()),
                                                json.get("dt_s").and_then(|v| v.as_f64()),
                                            ) {
                                                if dt > 0.0 && !crate::sanity::vet_yolo_inference(prev_pos as f32, curr_pos as f32, dt as f32) {
                                                    println!("[Rust-SANITY] Hallucination veto applied \u{2014} ignoring this telemetry frame.");
                                                    let _ = write_half.write_all("ACTION: VETO_HALLUCINATION\n".as_bytes()).await;
                                                    continue;
                                                }
                                            }
                                            
                                            // GAP-3 fix: Wire energy::manage_quantization.
                                            // When battery < 20%, switch AI models to INT8 and notify Python.
                                            if battery < crate::energy::LOW_BATTERY_QUANTIZE_PCT as f64 {
                                                let quant_mode = crate::energy::manage_quantization(battery as f32, Arc::clone(&xai_clone)).await;
                                                if quant_mode == "INT8" {
                                                    println!("[Rust-ENERGY] Battery low ({}%). Triggered INT8 quantization.", battery);
                                                    action_response = "ACTION: THROTTLE\n".to_string();
                                                }
                                            }
                                            
                                            if privacy_mode {
                                                println!("[Rust-PRIVACY] Governance locked. Sending PRIVACY_LOCKDOWN");
                                                action_response = "ACTION: PRIVACY_LOCKDOWN\n".to_string();
                                            } else if confidence < 0.30 {
                                                println!("[Rust-SOS] Confidence critical ({}). Sending SOS_DISPATCH", confidence);
                                                action_response = "ACTION: SOS_DISPATCH\n".to_string();
                                            } else if thermal >= 85.0 || thermal_status >= 3 {
                                                println!("[Rust-WARNING] Thermal overload ({}C, status={}). Sending THROTTLE", thermal, thermal_status);
                                                action_response = "ACTION: THROTTLE\n".to_string();
                                            }

                                            let hazard_type = json.get("hazard_type").and_then(|v| v.as_str()).unwrap_or("");
                                            if hazard_type == "Negative Obstacle" {
                                                match (
                                                    json.get("latitude").and_then(|v| v.as_f64()).filter(|v| v.is_finite() && (-90.0..=90.0).contains(v)),
                                                    json.get("longitude").and_then(|v| v.as_f64()).filter(|v| v.is_finite() && (-180.0..=180.0).contains(v)),
                                                ) {
                                                    (Some(lat), Some(lon)) => {
                                                        println!("[Rust-CIVIC] Negative obstacle detected. Logging to civic report.");
                                                        let _ = crate::telemetry::log_broken_sidewalk(lat, lon).await;
                                                    }
                                                    _ => {
                                                        println!("[Rust-CIVIC] Negative obstacle detected but no GPS fix available; skipping civic report rather than filing a fake location.");
                                                    }
                                                }
                                            }
                                            
                                            if let Err(e) = write_half.write_all(action_response.as_bytes()).await {
                                                println!("[Rust-IPC] Write failed: {}", e);
                                                break;
                                            }

                                        }
                                    }
                                    Ok(Ok(_)) => { break; }
                                    Ok(Err(_)) => { break; }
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

// Feature 7: Neural Interface P300 Hooks
async fn muse_eeg_listener() {
    println!("[Rust-EEG] Starting Muse EEG Neural Interface Listener on UDP 5559...");
    match tokio::net::UdpSocket::bind("127.0.0.1:5559").await {
        Ok(socket) => {
            let mut buf = [0u8; 1024];
            loop {
                if let Ok((len, _)) = socket.recv_from(&mut buf).await {
                    if let Ok(msg) = std::str::from_utf8(&buf[..len]) {
                        if msg.contains("P300_PANIC_SPIKE") {
                            // BUG-72 fix: de-duplicate the same way Guardian Angel does. A real
                            // panic spike shows up across several consecutive EEG samples, and
                            // without this each one fired its own Twilio SMS.
                            let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_secs();
                            let last = LAST_EEG_SOS_DISPATCH.load(Ordering::Relaxed);
                            if now.saturating_sub(last) < 60 && last != 0 {
                                println!("[Rust-EEG] Panic spike detected, but SOS recently dispatched for this. Suppressing duplicate webhook.");
                            } else {
                                LAST_EEG_SOS_DISPATCH.store(now, Ordering::Relaxed);
                                println!("[Rust-CRITICAL] Neural Panic Spike Detected! Bypassing agents to trigger SOS.");
                                tokio::spawn(dispatch_sos_webhook(
                                    "NEURAL_PANIC_P300",
                                    "EMERGENCY SOS: BlindAssistant User in distress! Type: NEURAL_PANIC_P300".to_string(),
                                    serde_json::json!({
                                        "alert_type": "NEURAL_PANIC_P300",
                                        "confidence_score": 0.0,
                                        "user_id": "BLIND_USER_001"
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
async fn latency_watchdog(thermal_load: f32, thermal_status: u8, xai_buffer: Arc<Mutex<XAIBuffer>>) {
    if thermal_load >= 85.0 || thermal_status >= 3 {
        println!("[Rust-WARNING] Thermal Overload ({}C, status={}). Throttling C++ Camera Resolution.", thermal_load, thermal_status);
        xai_buffer.lock().await.log_decision(DecisionLog {
            timestamp: std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_secs(),
            subsystem: "LatencyWatchdog".to_string(),
            action: "Throttle Camera Resolution".to_string(),
            reason: format!("Thermal load exceeded safety limit ({}C, status={})", thermal_load, thermal_status),
        });
    }
}

// Feature 107: Guardian Angel Protocol
async fn guardian_angel(confidence: f32) {
    if confidence < 0.30 {
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_secs();
        let last = LAST_SOS_DISPATCH.load(Ordering::Relaxed);
        if now.saturating_sub(last) < 60 && last != 0 {
            println!("[Rust-SOS] Confidence critical ({}%), but SOS recently dispatched. Suppressing duplicate webhook.", confidence * 100.0);
            return;
        }
        LAST_SOS_DISPATCH.store(now, Ordering::Relaxed);
        
        println!("[Rust-SOS] System Confidence critically low ({}%). Triggering webhook to human guide.", confidence);
        tokio::spawn(dispatch_sos_webhook(
            "AI_CONFIDENCE_CRITICAL",
            format!("EMERGENCY SOS: BlindAssistant User in distress! Confidence critical: {:.1}%", confidence * 100.0),
            serde_json::json!({
                "alert_type": "AI_CONFIDENCE_CRITICAL",
                "confidence_score": confidence,
                "ai_confidence": confidence,
                "user_id": "BLIND_USER_001"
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
    match std::env::var("IPC_SECRET") {
        Ok(s) if !s.is_empty() && s != "default_secret" => {}
        _ => {
            eprintln!("CRITICAL: IPC_SECRET environment variable is missing or insecure. Refusing to start.");
            std::process::exit(1);
        }
    }


    let xai_buffer = Arc::new(Mutex::new(XAIBuffer::new(10)));
    let xai_buffer_clone = Arc::clone(&xai_buffer);
    
    let telemetry_state = Arc::new(Mutex::new(TelemetryState {
        battery: 87.0, // Initial state
        thermal: 40.0,
        thermal_status: 0,
        confidence: 0.95,
        variance: 0.05,
        ambient_light: 128.0, // neutral mid-gray, matches agents.py's own frame_stats fallback
        motion_state: String::from("unknown"),
        has_variance: false,
    }));
    let telemetry_state_clone = Arc::clone(&telemetry_state);
    
    // Spawn watchdog and hardware threads
    tokio::spawn(heartbeat_monitor(xai_buffer_clone, telemetry_state_clone));
    tokio::spawn(muse_eeg_listener());
    tokio::spawn(telemetry::start_braille_gatt_server());
    
    let blackbox = Arc::new(Mutex::new(BlackBox::new(10, 1))); // 10 history seconds, 1 FPS
    
    // MOTION-02. This was seeded with five fabricated low readings and a comment naming what
    // they were pretending to be ("Low variance (sitting)").
    //
    // That mattered more than a placeholder normally would. `manage_yolo_sleep_state` averages
    // this window, so with a 5-second poll the fake values dominated it for the first 25 seconds
    // of every session — the window in which the user is putting the device on and starting to
    // walk — and the energy manager spent that time asserting the user was sitting still. Since
    // Python never sent a `variance` field at all until MOTION-01, in practice they dominated it
    // forever.
    //
    // Starting empty is the honest state: `manage_yolo_sleep_state` already returns false on an
    // empty slice, so "no accelerometer readings yet" now reads as "do not sleep the vision
    // models", which is the safe direction to be wrong in.
    let mut variance_history: Vec<f32> = Vec::new();
    // Deep-scan fix: this used to be a hardcoded literal (`vec![200.0, 210.0, ...]` checked
    // against a hardcoded "50.0 simulated dark tunnel" reading) re-checked identically every
    // single poll forever. Rust now receives a real `ambient_light` reading from Python's
    // heartbeat (sourced from SymbioticHITLAgent.frame_stats' mean_brightness), so this tracks
    // it the same way variance_history tracks variance: a rolling window of the last 5 real
    // readings, checked against the newest one before the newest one joins the window.
    let mut light_history: Vec<f32> = vec![128.0; 5];
    let mut last_crash_dump_ts: u64 = 0;
    
    loop {
        println!("\n[Rust-POLL] Checking system health...");
        
        let current_state = {
            let s = telemetry_state.lock().await;
            (s.battery, s.thermal, s.thermal_status, s.confidence, s.variance, s.ambient_light,
             s.motion_state.clone(), s.has_variance)
        };
        let (current_battery, current_thermal, current_thermal_status, current_confidence, current_variance, current_light,
             current_motion, have_variance) = current_state;
        if have_variance {
            println!("[Rust-POLL] Motion state: {} (accel variance {:.4})",
                     current_motion, current_variance);
        } else {
            println!("[Rust-POLL] Motion state: no accelerometer reading received yet \u{2014} \
                      energy management stays awake.");
        }
        
        // MOTION-02: only real readings enter the window. See TelemetryState::has_variance.
        if have_variance {
            if variance_history.len() >= 5 {
                variance_history.remove(0);
            }
            variance_history.push(current_variance);
        }
        
        let xai = Arc::clone(&xai_buffer);
        
        // Feature 110: System Latency Watchdog
        latency_watchdog(current_thermal, current_thermal_status, Arc::clone(&xai)).await;
        
        // Feature 107: Guardian Angel Protocol
        guardian_angel(current_confidence).await;
        
        {
            let mut bb = blackbox.lock().await;
            bb.log_telemetry(TelemetryFrame {
                timestamp: std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs(),
                camera_fps: 30,
                active_threats: if current_confidence < 0.5 { 1 } else { 0 },
                user_speed_ms: 1.2,
                battery_level: current_battery as u8,
            });
            // BUG-73 fix: gate with a 60s cooldown, matching the dedup window guardian_angel
            // already uses for the same underlying signal, so a sustained low-confidence period
            // dumps once at the onset rather than once every 5s each clobbering the last.
            let now_ts = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs();
            if current_confidence < 0.30 && now_ts.saturating_sub(last_crash_dump_ts) >= 60 {
                last_crash_dump_ts = now_ts;
                let _ = bb.trigger_crash_dump("CONFIDENCE_CRITICAL").await;
            }
        }
        
        // Feature 106: OOD Data Shift Detector — now fed real ambient_light telemetry (see
        // light_history above) instead of a hardcoded literal checked every cycle.
        if sanity::detect_ood_shift(&light_history, current_light) {
            println!("[Rust-GOVERNANCE] Throttling systems due to OOD shift (ambient light).");
        }
        if light_history.len() >= 5 {
            light_history.remove(0);
        }
        light_history.push(current_light);
        
        // Feature 99: Byzantine Fault Tolerance (Camera Swarm)
        // Honesty note (deep-scan finding, not fixable without hardware): this product ships
        // with one physical camera. cam1/cam2 below are two thresholds on the SAME
        // current_confidence value rather than independent votes, so cam2=true always implies
        // cam1=true, and with cam3 hardcoded false the "2-of-3 majority" can only ever resolve
        // to "is confidence > 0.6" — there is no real multi-camera consensus happening yet. Left
        // in place as the wiring point for when swarm hardware exists; the log line says so
        // explicitly rather than reading like three independent cameras agreed.
        let cam1 = current_confidence > 0.5;
        let cam2 = current_confidence > 0.6;
        let cam3 = false; // No second/third physical camera exists yet — placeholder input
        if sanity::arbitrate_camera_swarm(cam1, cam2, cam3) {
            println!("[Rust-BFT] (single-camera placeholder — not an independent multi-camera vote yet)");
        }
        
        // Feature 111 & 112: Energy Management
        energy::manage_quantization(current_battery, Arc::clone(&xai)).await;
        // MOTION-03. The bool this returns is deliberately still discarded, and that is a KNOWN
        // GAP rather than an oversight, recorded here so it stops being rediscovered: Feature 111
        // decides that YOLO should sleep, logs the decision to the XAI buffer, and has no channel
        // to enact it. The C++ command port (:5557) is an allowlist of specific tokens
        // (SEC-06) and does not accept a sleep command, so wiring this end without adding the
        // token and its handler on the C++ side would send a message that is silently dropped —
        // strictly worse than not sending it, because the log would then claim an action that
        // did not happen. Enacting it requires a C++ change; see docs/FEATURE_VERIFICATION_MATRIX.md
        // (Feature 111) for the full state of this one.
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
    async fn test_guardian_angel_trigger() {
        // Ensures dedup/saturating_sub runs without panicking across threshold crossings
        LAST_SOS_DISPATCH.store(u64::MAX, Ordering::Relaxed);
        guardian_angel(0.20).await;
        LAST_SOS_DISPATCH.store(0, Ordering::Relaxed);
        guardian_angel(0.95).await;
    }
}
