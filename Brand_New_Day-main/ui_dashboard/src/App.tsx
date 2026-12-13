import { useState, useEffect, useRef, useCallback } from 'react';
import './index.css';

// BUG-37 fix: every one of the five fetch() calls in this file sent no Authorization header, and
// the telemetry WebSocket carried no token — while main.py guards every REST route with
// Depends(verify_api_key) (HTTP Bearer) and closes both WS routes with WS_1008_POLICY_VIOLATION
// without a matching DASHBOARD_API_KEY. The dashboard could not successfully call the backend at
// all. Auth is centralised here so no call site can forget it again.
const API_BASE = import.meta.env.VITE_API_BASE ?? 'http://127.0.0.1:8000';
const WS_BASE = API_BASE.replace(/^http/, 'ws');

function getApiKey(): string {
  // Prefer a build-time key; fall back to one the caregiver pastes at the auth gate, which is kept
  // in sessionStorage so it dies with the tab rather than persisting on a shared machine.
  return (
    (import.meta.env.VITE_DASHBOARD_API_KEY as string | undefined) ??
    sessionStorage.getItem('dashboardApiKey') ??
    ''
  );
}

async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const key = getApiKey();
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      ...(init.headers ?? {}),
      ...(key ? { Authorization: `Bearer ${key}` } : {}),
    },
  });
  if (res.status === 403 || res.status === 401) {
    throw new Error('Authentication rejected by backend. Check DASHBOARD_API_KEY.');
  }
  return res;
}

interface CognitiveAgent {
  name: string;
  status: string;
  state: "active" | "warning" | "idle" | "";
}

interface TelemetryData {
  fps: number;
  latency: number;
  battery: number;
  threats: number;
  // Feature 115: 0..1 scene-demand score published by process_video_frame. Above ~0.75 the
  // orchestrator raises the urgency floor and defers routine speech, so a caregiver watching a
  // quiet dashboard needs to know the assistant is deliberately holding back rather than failing.
  cognitiveLoad: number;
}

interface FaceMatchState {
  state: 'known' | 'seen' | 'unknown' | null;
  name: string | null;
  intro_text: string | null;
  score: number | null;
}

interface DebriefData {
  debrief: string;
  wisdom?: {
    generalized_learnings?: string[];
    high_risk_zones?: string[];
  };
}

// Feature-request addition: one entry from python_engine/main.py's SystemLogHub. `seq` is a
// server-assigned monotonic counter -- used client-side to dedupe against the replayed history a
// fresh connection receives, in case a reconnect ever raced with a live broadcast of the same line.
// UI-04: MOTION-01's output, as published in the telemetry payload's `motion_state`.
interface MotionState {
  state: 'walking' | 'moving' | 'stopping' | 'standing' | 'sitting' | 'unknown' | string;
  variance?: number;
  step_hz?: number;
  posture_confidence?: string;
  reason?: string;
  seconds_in_state?: number;
  is_inferred_posture?: boolean;
}

// UI-04: AUDIO-02's PhoneAudioClient.status(). `connected: false` here is the single most
// important negative signal on this screen — it means the user is walking without guidance.
interface PhoneAudioStatus {
  host: string;
  port: number;
  connected: boolean;
  clips_delivered: number;
  clips_failed: number;
  last_error: string | null;
}

interface SystemLogEntry {
  seq: number;
  source: 'rust' | 'julia' | 'python' | 'phone_bridge' | string;
  line: string;
  level?: 'INFO' | 'WARN' | 'ERROR';
}

// Feature-request addition: severity color, independent of PROCESS_SOURCE_COLORS (source) above —
// the two are different axes (who logged it vs. how serious it is) and both stay visible at once.
const LOG_LEVEL_COLORS: Record<string, string> = {
  ERROR: '#f85149',
  WARN: '#d29922',
  INFO: '#8b949e',
};

// Feature-request addition: stable per-source colors for the Process Console panel, defined once
// at module scope rather than inside the component so they don't get recreated every render.
const PROCESS_SOURCE_COLORS: Record<string, string> = {
  rust: '#e07b39',      // rust-orange, the obvious choice
  julia: '#9558b2',     // Julia's own brand purple
  python: '#4b8bbe',    // Python's own brand blue
  phone_bridge: '#3fb950',
  // BUG-78 fix: the backend's SystemLogHub.TAIL_SOURCES gained a 'face_recognition' source
  // (main.py) — without an entry here it would still render, just uncolored and absent from the
  // filter-tab row below, as if it didn't exist.
  face_recognition: '#d4a017',
  mic_listener: '#c678dd',
};

function App() {
  // BUG-47 fix: this log line hardcoded "Deep-SORT tracker active" — the exact overclaim
  // docs/03_TRD.md §1.2 corrects everywhere else. No Deep SORT model exists in this codebase;
  // tracking is the hand-written Kalman filter in KalmanTracker.cpp. Same "don't claim what
  // isn't there" principle as the honesty banner below, just missed in this one seed log entry.
  const [logs, setLogs] = useState([
    { id: 1, type: 'info', text: '[SYSTEM] BLIND Assistant Core initialized.' },
    { id: 2, type: 'success', text: '[VISION] Kalman tracker active.' },
    { id: 3, type: 'info', text: '[AUDIO] Spatial HRTF beacon online.' }
  ]);

  // Feature-request addition: laptop-as-monitoring-station. Deliberately separate from `logs`
  // above (a short, curated activity feed of significant human-readable events) -- this is the
  // raw firehose: every console line from Rust, Julia, Python, and the in-process C++ module,
  // as sent by python_engine/main.py's SystemLogHub. Capped client-side too so a long session
  // can't grow this unboundedly even though the server-side ring buffer already caps at 500.
  const [systemLogs, setSystemLogs] = useState<SystemLogEntry[]>([]);
  const [systemLogFilter, setSystemLogFilter] = useState<string>('all');
  const [systemLogSearch, setSystemLogSearch] = useState<string>('');
  const [systemLogLevelFilter, setSystemLogLevelFilter] = useState<string>('all');
  // UI-03: tail-following state. The ref is what the scroll effect reads (it must not re-run the
  // effect when it changes); the state is only so the "Jump to latest" affordance can render.
  const consolePinnedRef = useRef<boolean>(true);
  const [consoleFollowing, setConsoleFollowing] = useState<boolean>(true);

  // UI-04: the three things this pass added to the telemetry payload, each of which answers a
  // question the dashboard previously could not:
  //   motionState  — what the user's body is doing (MOTION-01). Carries its own
  //                  posture_confidence, because "sitting" is inferred and a caregiver acting on
  //                  it needs to know that.
  //   phoneAudio   — whether guidance is actually reaching the phone (AUDIO-02). The user cannot
  //                  report that they have stopped being spoken to; this is the only place it is
  //                  visible.
  //   latencyBudget— the compute budget and how often this session has missed it (LATENCY-03).
  //                  A latency number with no budget beside it cannot be read as good or bad.
  const [motionState, setMotionState] = useState<MotionState | null>(null);
  const [phoneAudio, setPhoneAudio] = useState<PhoneAudioStatus | null>(null);
  const [audioTarget, setAudioTarget] = useState<string | null>(null);
  const [latencyBudget, setLatencyBudget] = useState<{ ms: number; breaches: number } | null>(null);
  const [stageLatency, setStageLatency] = useState<Record<string, number> | null>(null);
  const seenLogSeqs = useRef<Set<number>>(new Set());
  const processConsoleRef = useRef<HTMLDivElement>(null);
  
  const [telemetry, setTelemetry] = useState<TelemetryData>({
    fps: 120,
    latency: 12,
    battery: 87,
    threats: 0,
    cognitiveLoad: 0
  });

  const [videoFrame, setVideoFrame] = useState<string | null>(null);
  
  const [showDebrief, setShowDebrief] = useState(false);
  const [debriefData, setDebriefData] = useState<DebriefData | null>(null);
  const [isConsolidating, setIsConsolidating] = useState(false);
  const [sosActive, setSosActive] = useState(false);
  const [currentView, setCurrentView] = useState<'user' | 'caregiver'>('user');
  const [caregiverActionStatus, setCaregiverActionStatus] = useState<string | null>(null);
  
  const [honestyFeatures, setHonestyFeatures] = useState<any>(null);
  const [showHonesty, setShowHonesty] = useState(false);

  // Face Recognition: advisory identity badge (updated from telemetry WS messages)
  const [faceMatch, setFaceMatch] = useState<FaceMatchState>({
    state: null, name: null, intro_text: null, score: null
  });

  // BUG-38 fix: `isCloudAuthenticated` and `setIsCloudAuthenticated` were referenced at the auth
  // gate below but never declared anywhere in the file. `npx tsc -b` failed with two TS2304 errors,
  // so the dashboard did not build at all — and CI never caught it because .github/workflows/ci.yml
  // has no UI job (see CI-01). Declared here with the paste-a-key flow the gate implies.
  const [isCloudAuthenticated, setIsCloudAuthenticated] = useState<boolean>(() => Boolean(getApiKey()));
  const [apiKeyInput, setApiKeyInput] = useState('');
  const [pendingAction, setPendingAction] = useState<string | null>(null);
  const [connectionError, setConnectionError] = useState<string | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  
  const [cognitiveAgents, setCognitiveAgents] = useState<Record<string, CognitiveAgent>>({
    shadow_evaluator: { name: "Shadow Evaluator", status: "Veto active", state: "warning" },
    temporal_planner: { name: "Temporal Planner", status: "Navigating to Kitchen", state: "active" },
    symbiotic_hitl: { name: "Symbiotic HITL", status: "Awaiting lighting adj.", state: "warning" },
    social_dynamics: { name: "Social Dynamics", status: "Idle", state: "" }
  });

  const handleEndTrip = async () => {
    setIsConsolidating(true);
    try {
      const response = await apiFetch("/api/end_trip", { method: "POST" });
      const data = await response.json();
      setDebriefData(data);
      setShowDebrief(true);
      setConnectionError(null);
    } catch (e) {
      console.error("End trip error:", e);
      setConnectionError(e instanceof Error ? e.message : String(e));
    }
    setIsConsolidating(false);
  };

  const handleCleanup = async () => {
    try {
      await apiFetch("/api/memory_cleanup", { method: "POST" });
      setConnectionError(null);
      alert("Memory forgetting curve cleanup triggered.");
    } catch (e) {
      console.error(e);
      setConnectionError(e instanceof Error ? e.message : String(e));
    }
  };

  // BUG-39 fix: the four caregiver override buttons each inlined their own duplicated fetch with
  // its own unauthenticated call and its own copy of the disable/restore logic. Consolidated so
  // they all go through apiFetch and surface failures instead of silently doing nothing.
  const sendCaregiverAction = useCallback(async (alertType: string) => {
    try {
      const res = await apiFetch("/api/emergency_dispatch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          alert_type: alertType,
          confidence_score: 1.0,
          user_id: "BLIND_USER_001",
        }),
      });
      const data = await res.json();
      setCaregiverActionStatus(data.status);
      setConnectionError(null);
    } catch (e) {
      console.error(`Caregiver action ${alertType} failed`, e);
      setConnectionError(e instanceof Error ? e.message : String(e));
      setCaregiverActionStatus(null);
    }
  }, []);

  const handleVoiceQuery = async () => {
    const query = window.prompt("Speak your query (simulated voice-to-text):") || "Where am I?";
    if (!query) return;
    
    setLogs(prev => {
      const newLogs = [...prev, { id: Date.now(), type: 'info', text: `[VOICE] You asked: "${query}"` }];
      if (newLogs.length > 20) newLogs.shift();
      return newLogs;
    });

    try {
      const response = await apiFetch("/api/voice_query", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query })
      });
      const data = await response.json();
      setConnectionError(null);

      setLogs(prev => {
        const newLogs = [...prev, { id: Date.now(), type: 'info', text: `[AI] ${data.response}` }];
        if (newLogs.length > 20) newLogs.shift();
        return newLogs;
      });
    } catch (e) {
      console.error("Voice Query failed", e);
      setConnectionError(e instanceof Error ? e.message : String(e));
    }
  };

  useEffect(() => {
    if (!isCloudAuthenticated) return;

    // /api/honesty_status is deliberately unauthenticated in main.py, but route it through
    // apiFetch anyway so a future guard on it does not silently break the banner.
    apiFetch("/api/honesty_status")
      .then(res => res.json())
      // main.py returns {status, features: <the whole features.json payload>}; the payload is the
      // object with the counts, so keep it whole rather than reaching for a `.features` list.
      .then(data => setHonestyFeatures(data.features))
      .catch(e => console.error("Failed to load honesty status", e));

    let closedByUs = false;

    // BUG-37 fix: the socket was opened with no `?token=`, so main.py's
    // websocket_telemetry_endpoint closed it immediately with WS_1008_POLICY_VIOLATION and the
    // dashboard sat forever on "Waiting for WebRTC Video Stream...".
    // BUG-40 fix: there was also no reconnect. A single backend restart — or the 1008 close above —
    // left the caregiver view permanently dead with no visible indication, which for a remote
    // safety monitor is worse than an obvious failure. Reconnects with backoff and surfaces state.
    const connect = () => {
      const token = encodeURIComponent(getApiKey());
      const ws = new WebSocket(`${WS_BASE}/ws/telemetry?token=${token}`);
      wsRef.current = ws;

      ws.onopen = () => {
        setConnectionError(null);
        setLogs(prev => {
          const newLogs = [...prev, { id: Date.now(), type: 'success', text: '[LINK] Telemetry stream connected.' }];
          if (newLogs.length > 20) newLogs.shift();
          return newLogs;
        });
      };

      ws.onclose = (ev) => {
        if (closedByUs) return;
        // 1008 means the backend rejected our token — retrying identically will never succeed.
        if (ev.code === 1008) {
          setConnectionError('Telemetry rejected: invalid or missing DASHBOARD_API_KEY.');
          sessionStorage.removeItem('dashboardApiKey');
          setIsCloudAuthenticated(false);
          return;
        }
        setConnectionError('Telemetry stream lost. Reconnecting...');
        reconnectRef.current = setTimeout(connect, 3000);
      };

      ws.onerror = () => {
        setConnectionError('Telemetry stream error.');
      };

      ws.onmessage = handleMessage;
    };

    const handleMessage = (event: MessageEvent) => {
      // UI-01 (pairs with VIDEO-06 in main.py). Camera frames now arrive as BINARY WebSocket
      // messages; everything else is still JSON text on the same socket. Checking the type of
      // event.data is how the two are told apart, and it has to happen before JSON.parse — a
      // Blob handed to JSON.parse stringifies to "[object Blob]" and throws, which the catch
      // below would swallow into a console error once per frame while the feed stayed black.
      //
      // The object URL is revoked as soon as it is replaced. Without that, thirty Blob URLs a
      // second are retained for the lifetime of the tab: a monitoring dashboard is left open for
      // hours, and this is the difference between steady memory and a browser tab that has to be
      // reloaded every twenty minutes.
      if (typeof event.data !== 'string') {
        const url = URL.createObjectURL(event.data as Blob);
        setVideoFrame(prev => {
          if (prev && prev.startsWith('blob:')) URL.revokeObjectURL(prev);
          return url;
        });
        return;
      }
      try {
        const message = JSON.parse(event.data);
        if (message.type === "video_frame") {
          // Retained for compatibility with an older backend on the other end of this socket.
          setVideoFrame(`data:image/jpeg;base64,${message.data}`);
        } else if (message.type === "telemetry") {
          const data = message.data;
          
          let hasThreat = false;
          let threatMsg = '';
          
          if (data.julia_physics && data.julia_physics.critical_threat_flag) {
            hasThreat = true;
            const ttc = typeof data.julia_physics.ttc_seconds === 'number' ? data.julia_physics.ttc_seconds.toFixed(2) : data.julia_physics.ttc_seconds ?? '?';
            threatMsg = `[CRITICAL] Collision Imminent. TTC: ${ttc}s`;
          } else if (data.label) {
            threatMsg = `[VISION] Object detected: ${data.label}`;
          }
          
          if (threatMsg) {
            setLogs(prev => {
              const newLogs = [...prev, { id: Date.now(), type: hasThreat ? 'critical' : 'info', text: threatMsg }];
              if (newLogs.length > 20) newLogs.shift();
              return newLogs;
            });
          }
          
          if (data.cognitive_agents) {
            setCognitiveAgents(data.cognitive_agents);
          }

          // Face recognition advisory badge — forwarded in telemetry when FACE_REC_ENABLED=1
          if (data.face_recognition) {
            const fr = data.face_recognition;
            setFaceMatch({
              state: fr.state ?? null,
              name: fr.name ?? null,
              intro_text: fr.intro_text ?? null,
              score: fr.score ?? null,
            });
          }

          // UI-04: absent keys leave the previous value alone rather than resetting to a
          // placeholder — the same per-field-optional rule the Rust heartbeat parser follows,
          // and for the same reason: the frame path and the 2 s heartbeat publish overlapping
          // subsets of this payload, so a missing key means "not reported by THIS message", not
          // "no longer true".
          if (data.motion_state) setMotionState(data.motion_state);
          if (data.phone_audio) setPhoneAudio(data.phone_audio);
          if (data.audio_output_target) setAudioTarget(data.audio_output_target);
          if (data.stage_latency_ms) setStageLatency(data.stage_latency_ms);
          if (data.latency_budget_ms !== undefined) {
            setLatencyBudget({
              ms: data.latency_budget_ms,
              breaches: data.latency_budget_breaches ?? 0,
            });
          }

          setTelemetry(prev => ({
            ...prev,
            threats: hasThreat ? prev.threats + 1 : prev.threats,
            fps: data.fps !== undefined ? data.fps : prev.fps,
            latency: data.latency !== undefined ? data.latency : prev.latency,
            battery: data.battery !== undefined ? data.battery : prev.battery,
            cognitiveLoad: data.cognitive_load !== undefined ? data.cognitive_load : prev.cognitiveLoad
          }));
        } else if (message.type === "governance_alert") {
          if (message.action === "SOS_DISPATCH") {
            setSosActive(true);
            setLogs(prev => {
              const newLogs = [...prev, { id: Date.now(), type: 'critical', text: '[RUST GUARDIAN] AI Confidence Critical! SOS Dispatched!' }];
              if (newLogs.length > 20) newLogs.shift();
              return newLogs;
            });
          } else if (message.action === "THROTTLE") {
            setLogs(prev => {
              const newLogs = [...prev, { id: Date.now(), type: 'warning', text: '[RUST WATCHDOG] Thermal high. Throttling engine.' }];
              if (newLogs.length > 20) newLogs.shift();
              return newLogs;
            });
          }
        } else if (message.type === "adl_alert") {
          setLogs(prev => {
            const isCritical = message.severity === "critical";
            const prefix = isCritical ? "[CRITICAL ADL]" : "[ADL WARNING]";
            const newLogs = [...prev, { id: Date.now(), type: isCritical ? 'critical' : 'warning', text: `${prefix} ${message.message}` }];
            if (newLogs.length > 20) newLogs.shift();
            return newLogs;
          });
        } else if (message.type === "system_log") {
          // Dedup by seq: a fresh connection replays recent history (main.py's connect_telemetry)
          // before any new live broadcasts arrive on the same socket -- normally disjoint, but a
          // reconnect could in principle race a broadcast that was already mid-flight.
          if (!seenLogSeqs.current.has(message.seq)) {
            seenLogSeqs.current.add(message.seq);
            setSystemLogs(prev => {
              // UI-02. `level` was missing from this object literal, and that single omission
              // disabled the entire severity feature that everything around it was built for.
              //
              // The backend classifies every line (SystemLogHub._classify_level, which parses
              // this process's own structured JSON log lines and falls back to a keyword
              // heuristic for Rust/Julia/raw prints) and sends `level` on every message. The
              // SystemLogEntry interface declares it. LOG_LEVEL_COLORS defines the three colours.
              // The renderer reads `entry.level ?? 'INFO'` and the filter row offers
              // INFO/WARN/ERROR buttons. All of that was correct — and the value never made it
              // into state, so `entry.level` was always undefined:
              //
              //   - every line rendered grey, at INFO, including every ERROR;
              //   - the WARN and ERROR filter tabs always matched zero rows, so a caregiver
              //     filtering for errors saw an empty console and would reasonably conclude
              //     there were none.
              //
              // A log viewer that shows errors in the same colour as routine chatter, and whose
              // error filter reports "nothing", is worse than one with no severity feature at
              // all, because it answers the question confidently and wrongly.
              const next = [...prev, { seq: message.seq, source: message.source,
                                       line: message.line, level: message.level }];
              if (next.length > 500) {
                const dropped = next.shift();
                if (dropped) seenLogSeqs.current.delete(dropped.seq);
              }
              return next;
            });
          }
        }
      } catch (e) {
        console.error("Error parsing WebSocket message", e);
      }
    };

    connect();

    return () => {
      closedByUs = true;
      if (reconnectRef.current) clearTimeout(reconnectRef.current);
      wsRef.current?.close();
    };
  }, [isCloudAuthenticated]);

  // Feature-request addition: keep the Process Console pinned to the newest line as new ones
  // arrive, like a real terminal -- otherwise a live-updating log the user isn't actively
  // scrolled-up-in would silently stop being useful within seconds.
  useEffect(() => {
    const el = processConsoleRef.current;
    if (!el) return;
    // UI-03. This used to force scrollTop unconditionally on every new line. At the rate this
    // console fills, that makes it impossible to read anything: an operator who scrolls up to
    // look at an error is yanked back to the bottom within ~30 ms, every time.
    //
    // Standard terminal behaviour instead — follow the tail only while the view is already at
    // the bottom, and leave it alone the moment the operator scrolls away. `atBottom` is
    // recomputed from the PREVIOUS render's scroll position, before the new content changes the
    // measurement, which is why it is read at the top of the effect rather than after.
    if (consolePinnedRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [systemLogs, systemLogFilter, systemLogLevelFilter, systemLogSearch]);

  // UI-03: whether the console is currently tracking the tail. A small tolerance rather than an
  // exact equality test, because fractional device pixel ratios make scrollTop + clientHeight
  // land a pixel or so short of scrollHeight at the true bottom on most displays.
  const handleConsoleScroll = useCallback(() => {
    const el = processConsoleRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    const pinned = distanceFromBottom < 24;
    consolePinnedRef.current = pinned;
    setConsoleFollowing(pinned);
  }, []);

  if (!isCloudAuthenticated) {
    // BUG-38 fix: the original gate was a single button that flipped a nonexistent state variable
    // to `true` without ever obtaining a credential — so even had it compiled, it would have
    // dropped the user into a dashboard whose every request was then rejected with 403.
    return (
      <div
        style={{
          display: 'flex', flexDirection: 'column', justifyContent: 'center', alignItems: 'center',
          height: '100vh', background: '#000', color: 'var(--primary-accent)', gap: '16px',
        }}
      >
        <h1 style={{ fontSize: '1.6rem', letterSpacing: '2px' }}>BLIND Assistant — Caregiver Access</h1>
        <p style={{ color: '#888', maxWidth: '460px', textAlign: 'center' }}>
          Enter the operator key configured as <code>DASHBOARD_API_KEY</code> on the device.
          The key is held for this browser tab only and is never written to durable storage.
        </p>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            const key = apiKeyInput.trim();
            if (!key) return;
            sessionStorage.setItem('dashboardApiKey', key);
            setApiKeyInput('');
            setConnectionError(null);
            setIsCloudAuthenticated(true);
          }}
          style={{ display: 'flex', gap: '10px' }}
        >
          <label htmlFor="api-key" style={{ position: 'absolute', left: '-9999px' }}>Dashboard API key</label>
          <input
            id="api-key"
            type="password"
            autoComplete="off"
            value={apiKeyInput}
            onChange={(e) => setApiKeyInput(e.target.value)}
            placeholder="DASHBOARD_API_KEY"
            style={{
              padding: '12px 16px', fontSize: '1rem', minWidth: '320px', background: '#111',
              color: '#fff', border: '1px solid #444', borderRadius: '4px',
            }}
          />
          <button
            type="submit"
            disabled={!apiKeyInput.trim()}
            style={{
              padding: '12px 24px', fontSize: '1rem', fontWeight: 'bold',
              background: 'var(--primary-accent)', color: '#000', border: 'none',
              borderRadius: '4px', cursor: apiKeyInput.trim() ? 'pointer' : 'not-allowed',
            }}
          >
            Connect
          </button>
        </form>
        {connectionError && (
          <p role="alert" style={{ color: 'var(--danger-accent)' }}>{connectionError}</p>
        )}
      </div>
    );
  }

  return (
    <div className="dashboard-container" role="main" aria-label="Blind Assistant Telemetry Dashboard">
      <header role="banner" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', position: 'relative', overflow: 'hidden' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '20px' }}>
          <h1 aria-label="Blind Assistant Telemetry">BLIND Assistant <span>Telemetry</span></h1>
          <div className="status-badge" aria-live="polite" style={{ background: 'var(--primary-soft)', color: 'var(--primary-accent)', borderColor: 'var(--primary-edge)' }}>
            <div className="dot" aria-hidden="true" style={{ background: 'var(--primary-accent)', boxShadow: '0 0 10px var(--primary-accent)' }}></div>
            System Online
          </div>
          <button 
            onClick={() => setShowHonesty(!showHonesty)}
            style={{ padding: '4px 8px', background: 'rgba(255,165,0,0.2)', color: 'orange', border: '1px solid orange', borderRadius: '4px', cursor: 'pointer', fontSize: '0.8rem' }}
          >
            Honesty Banner: {showHonesty ? "Hide" : "Show"}
          </button>
        </div>
        <div>
          <button 
            onClick={handleVoiceQuery}
            style={{ padding: '8px 16px', background: 'var(--primary-accent)', color: '#000', border: 'none', borderRadius: '4px', cursor: 'pointer', fontWeight: 'bold', marginRight: '10px' }}
          >
            Simulate Voice Query
          </button>
          <button 
            onClick={() => setCurrentView(v => v === 'user' ? 'caregiver' : 'user')}
            style={{ padding: '8px 16px', background: 'var(--primary-accent)', color: '#000', border: 'none', borderRadius: '4px', cursor: 'pointer', fontWeight: 'bold' }}
          >
            Switch to {currentView === 'user' ? 'Caregiver' : 'User'} View
          </button>
        </div>
      </header>
      
      {/* BUG-40 fix: backend failures were logged to console.error only. A caregiver watching a
          blind user's live telemetry had no way to tell a quiet system from a dead link. */}
      {connectionError && (
        <div
          role="alert"
          style={{
            padding: '10px 20px', background: 'rgba(255, 8, 68, 0.15)',
            borderBottom: '1px solid var(--danger-accent)', color: 'var(--danger-accent)',
            fontWeight: 'bold',
          }}
        >
          ⚠ {connectionError}
        </div>
      )}

      {/* Honesty Banner. It reports what scan_features.py can actually prove — that a
          `Feature N:` comment exists in the source — and says outright that this is not the same
          as a verified working feature (Implementation Plan P0-R3).

          The previous version read `f.status` and colour-coded it Real / Mocked / Pending. No
          version of features.json has ever carried a `status` field, so every feature rendered as
          "❌ Pending" — the banner presented as the demo centrepiece was showing a constant. */}
      {showHonesty && honestyFeatures && (
        <div style={{ padding: '10px 20px', background: 'rgba(255,165,0,0.1)', borderBottom: '1px solid orange', color: 'orange', fontSize: '0.9rem' }}>
          <strong>Honesty Mode — source-comment index, not a verification.</strong>{' '}
          {honestyFeatures.referenced ?? 0} of {honestyFeatures.total_blueprint_features ?? 135}{' '}
          blueprint features are referenced in source
          ({honestyFeatures.software_referenced ?? 0} software,{' '}
          {honestyFeatures.hardware_referenced ?? 0} hardware bridges).
          {honestyFeatures.missing?.length > 0 && (
            <> Not referenced at all: {honestyFeatures.missing.join(', ')} — all hardware-dependent.</>
          )}
          <div style={{ marginTop: '6px', opacity: 0.85 }}>
            A reference proves a comment exists. Features whose output is an approximation label
            themselves at runtime (<code>[CLASSICAL]</code>, <code>[OFFLINE …]</code>,
            <code>[OCR UNAVAILABLE]</code>).
          </div>
        </div>
      )}

      <aside className="left-panel" role="complementary" aria-label="System Vitals">
        <div className="glass-panel" style={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
          <h2>System vitals</h2>
          {/* UI-05. The tiles are now ordered by how urgently a caregiver needs them, not by the
              order they happened to be written in, and each one that CAN be over a threshold now
              renders against that threshold instead of as a bare number. A latency of "47" means
              nothing on its own; "47 / 50 ms" is readable at a glance from across a room, which
              is how a monitoring station is actually used. */}
          <div className="stat-grid" aria-live="polite">
            <div className={`stat ${telemetry.threats > 0 ? 'stat--alert' : ''}`}>
              <span className="stat__label">Active threats</span>
              <span className="stat__value" aria-label={`Active threats: ${telemetry.threats}`}>
                {telemetry.threats}
              </span>
            </div>

            <div className={`stat ${latencyBudget && telemetry.latency > latencyBudget.ms ? 'stat--alert' : ''}`}>
              <span className="stat__label">Pipeline latency</span>
              <span
                className="stat__value"
                aria-label={
                  latencyBudget
                    ? `Pipeline latency ${telemetry.latency} of ${latencyBudget.ms} millisecond budget`
                    : `Pipeline latency ${telemetry.latency} milliseconds`
                }
              >
                {telemetry.latency}
                {latencyBudget && <span className="stat__unit"> / {latencyBudget.ms} ms</span>}
              </span>
              {/* LATENCY-03: laptop compute only. Naming the scope on the tile is the whole
                  point — this is NOT glass-to-glass, and a caregiver reading 12 ms while the
                  user reacts to a 115 ms old world is the dangerous misreading. */}
              <span className="stat__sub">
                laptop compute
                {latencyBudget && latencyBudget.breaches > 0
                  ? ` \u00b7 ${latencyBudget.breaches} over budget`
                  : ''}
              </span>
            </div>

            <div className="stat">
              <span className="stat__label">Frame rate</span>
              <span className="stat__value" aria-label={`Frame rate ${telemetry.fps} per second`}>
                {telemetry.fps}<span className="stat__unit"> fps</span>
              </span>
            </div>

            {/* UI-04 / MOTION-01. New tile: what the user's body is doing. `posture_confidence`
                is rendered beside the state and never hidden — "sitting (inferred)" and
                "walking" are different kinds of claim and must not look alike. */}
            <div className={`stat ${motionState?.state === 'walking' ? 'stat--good' : ''}`}>
              <span className="stat__label">Motion state</span>
              <span
                className="stat__value stat__value--text"
                title={motionState?.reason ?? 'No accelerometer data.'}
                aria-label={
                  motionState
                    ? `Motion state ${motionState.state}. ${motionState.reason}`
                    : 'Motion state unknown; no accelerometer data.'
                }
              >
                {motionState?.state ?? '\u2014'}
              </span>
              <span className="stat__sub">
                {motionState
                  ? motionState.is_inferred_posture
                    ? `inferred \u00b7 ${motionState.posture_confidence ?? 'none'} confidence`
                    : typeof motionState.step_hz === 'number'
                      ? `${motionState.step_hz.toFixed(1)} Hz cadence`
                      : motionState.reason ?? 'no cadence'
                  : 'no IMU'}
              </span>
            </div>

            {/* UI-04 / AUDIO-02. The most important negative signal on this screen: a
                disconnected phone means the user is walking without spoken guidance, and they
                have no way to report it. */}
            <div className={`stat ${phoneAudio && !phoneAudio.connected ? 'stat--alert' : phoneAudio ? 'stat--good' : ''}`}>
              <span className="stat__label">Guidance audio</span>
              <span
                className="stat__value stat__value--text"
                title={phoneAudio?.last_error ?? undefined}
                aria-label={
                  phoneAudio
                    ? phoneAudio.connected
                      ? `Guidance audio reaching the phone. ${phoneAudio.clips_delivered} clips delivered.`
                      : `Guidance audio NOT reaching the phone. ${phoneAudio.last_error ?? 'link down'}`
                    : 'Guidance audio status unknown.'
                }
              >
                {phoneAudio ? (phoneAudio.connected ? 'phone \u2713' : 'phone \u2715') : '\u2014'}
              </span>
              <span className="stat__sub">
                {phoneAudio
                  ? `${audioTarget ?? 'both'} \u00b7 ${phoneAudio.clips_delivered} sent`
                  : audioTarget ?? 'unknown'}
              </span>
            </div>

            <div className="stat">
              <span className="stat__label">Battery</span>
              <span className="stat__value" aria-label={`Battery ${telemetry.battery.toFixed(1)} percent`}>
                {telemetry.battery.toFixed(0)}<span className="stat__unit">%</span>
              </span>
            </div>

            <div className={`stat ${telemetry.cognitiveLoad >= 0.75 ? 'stat--warn' : ''}`}>
              <span className="stat__label">Cognitive load</span>
              <span
                className="stat__value"
                aria-label={
                  telemetry.cognitiveLoad >= 0.75
                    ? `Cognitive load ${telemetry.cognitiveLoad.toFixed(2)}. Routine guidance is being deferred; critical alerts still speak.`
                    : `Cognitive load ${telemetry.cognitiveLoad.toFixed(2)}. All guidance is speaking.`
                }
              >
                {telemetry.cognitiveLoad.toFixed(2)}
              </span>
              <span className="stat__sub">
                {telemetry.cognitiveLoad >= 0.75 ? 'deferring routine speech' : 'all guidance speaking'}
              </span>
            </div>
          </div>

          {/* LATENCY-03: the per-stage breakdown, only when the pipeline is actually over
              budget. Shown then and only then because "where did the time go" is a question
              nobody has while the answer is "nowhere, it is fast". */}
          {stageLatency && latencyBudget && telemetry.latency > latencyBudget.ms && (
            <div className="stage-breakdown" role="note">
              <span className="stage-breakdown__title">Over budget \u2014 cumulative stage times</span>
              {Object.entries(stageLatency).map(([stage, ms]) => (
                <span key={stage} className="stage-breakdown__row">
                  <span>{stage}</span><span>{ms} ms</span>
                </span>
              ))}
            </div>
          )}

          {/* Face Recognition — advisory identity badge */}
          <h2>Face Recognition</h2>
          <div
            className="telemetry-item"
            style={{ gridColumn: '1 / -1', padding: '12px', marginBottom: '16px' }}
            aria-live="polite"
            aria-label="Face recognition status"
            id="face-recognition-status"
          >
            {faceMatch.state === 'known' && (
              <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
                <span style={{
                  background: '#22c55e', borderRadius: '6px',
                  padding: '2px 10px', fontWeight: 700, color: '#fff', fontSize: '0.85rem'
                }}>KNOWN</span>
                <span style={{ color: '#e2e8f0', fontWeight: 600 }}>{faceMatch.name}</span>
                {faceMatch.intro_text && (
                  <span style={{ color: '#94a3b8', fontSize: '0.85rem' }}>{faceMatch.intro_text}</span>
                )}
                {faceMatch.score !== null && (
                  <span style={{ color: '#64748b', fontSize: '0.78rem', marginLeft: 'auto' }}>
                    score {(faceMatch.score * 100).toFixed(1)}%
                  </span>
                )}
              </div>
            )}
            {faceMatch.state === 'seen' && (
              <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                <span style={{
                  background: '#f59e0b', borderRadius: '6px',
                  padding: '2px 10px', fontWeight: 700, color: '#fff', fontSize: '0.85rem'
                }}>SEEN BEFORE</span>
                <span style={{ color: '#94a3b8', fontSize: '0.9rem' }}>Person recognised — awaiting caregiver approval</span>
              </div>
            )}
            {faceMatch.state === 'unknown' && (
              <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                <span style={{
                  background: '#334155', borderRadius: '6px',
                  padding: '2px 10px', fontWeight: 700, color: '#94a3b8', fontSize: '0.85rem'
                }}>UNKNOWN</span>
                <span style={{ color: '#64748b', fontSize: '0.85rem' }}>No match — offer to enroll</span>
              </div>
            )}
            {faceMatch.state === null && (
              <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                <span style={{
                  background: '#1e293b', border: '1px solid #334155', borderRadius: '6px',
                  padding: '2px 10px', fontWeight: 700, color: '#475569', fontSize: '0.85rem'
                }}>INACTIVE</span>
                <span style={{ color: '#475569', fontSize: '0.82rem' }}>Set FACE_REC_ENABLED=1 to activate</span>
              </div>
            )}
          </div>

          <h2>Cognitive Agents</h2>

          <div className="agent-list" aria-live="polite">
            {Object.values(cognitiveAgents).map((agent: any, idx) => (
              <div key={idx} className={`agent-item ${agent.state}`}>
                <div>
                  <div className="agent-name">{agent.name}</div>
                  <div className="agent-status" aria-label={`Status for ${agent.name}: ${agent.status}`}>{agent.status}</div>
                </div>
              </div>
            ))}
          </div>
        </div>
      </aside>

      <main className="center-panel" role="region" aria-label="Live Vision Feed">
        <div className="glass-panel" style={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
          <h2>Spatial Vision Feed</h2>
          <div className="vision-feed-placeholder" style={{ border: videoFrame ? 'none' : '1px solid var(--border)', boxShadow: videoFrame ? '0 0 44px -10px var(--primary-edge)' : 'none' }}>
            {/* Phase 4: Replace WebSocket base64 img with WebRTC <video> tag */}
            {videoFrame ? (
              <img src={videoFrame} alt="Live Vision Feed" onError={(e) => { e.currentTarget.style.display = 'none'; }} style={{ width: '100%', height: '100%', objectFit: 'cover', borderRadius: '12px' }} />
            ) : (
              <div style={{ color: 'var(--text-secondary)', textAlign: 'center', marginTop: '40%' }}>
                <p>Waiting for WebRTC Video Stream...</p>
              </div>
            )}
          </div>
        </div>
      </main>

      <aside className="right-panel" role="complementary" aria-label="System Controls and Logs">
        <div className="glass-panel" style={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
          <h2>RAG Memory & Routing</h2>
          <div className="telemetry-grid" style={{ marginBottom: '20px' }}>
            <div className="telemetry-item" style={{ gridColumn: '1 / -1' }}>
              <span className="telemetry-label">Current Objective</span>
              <span className="telemetry-value" style={{ fontSize: '1.2rem' }} aria-live="polite">SAFEST PATH</span>
            </div>
            <div className="telemetry-item" style={{ gridColumn: '1 / -1', display: 'flex', gap: '10px' }}>
              <button 
                onClick={handleEndTrip} 
                disabled={isConsolidating}
                aria-busy={isConsolidating}
                aria-label="End Trip and Consolidate Memory"
                style={{ flex: 1, padding: '10px', background: 'var(--primary-accent)', color: '#000', border: 'none', borderRadius: '4px', fontWeight: 'bold', cursor: isConsolidating ? 'wait' : 'pointer' }}
              >
                {isConsolidating ? 'Consolidating...' : 'End Trip & Consolidate'}
              </button>
              <button 
                onClick={handleCleanup}
                aria-label="Clean Memory"
                style={{ flex: 1, padding: '10px', background: '#333', color: '#fff', border: '1px solid #555', borderRadius: '4px', cursor: 'pointer' }}
              >
                Clean Memory
              </button>
            </div>
            <div className="telemetry-item">
              <span className="telemetry-label">Episodic Logs</span>
              <span className="telemetry-value">2,419</span>
            </div>
            <div className="telemetry-item">
              <span className="telemetry-label">Cull Threshold</span>
              <span className="telemetry-value">7 Days</span>
            </div>
          </div>
          
          <h2>System Logs</h2>
          {/* P1-5 fix: "assertive" forces a screen reader to interrupt whatever it's currently
              announcing every time a new log line lands, including routine info-level chatter.
              On a dashboard meant for a sighted caregiver watching a blind user's live feed, that
              is disruptive rather than urgent. "polite" queues announcements after the current one
              finishes — genuinely urgent alerts (ADL warnings, governance alerts) are already
              pushed through their own dedicated broadcast paths, not this log stream. */}
          <div className="log-terminal" role="log" aria-live="polite" aria-atomic="false">
            {logs.map(log => (
              <div key={log.id} className={`log-entry ${log.type}`}>
                {log.text}
              </div>
            ))}
          </div>

          {/* Feature-request addition: laptop-as-monitoring-station. Named "Process Console" --
              deliberately distinct from "System Logs" above, which is a short curated feed of
              significant events, not raw output. This is the raw firehose from every language in
              the system: Rust, Julia, Python, and the in-process C++ module (see SystemLogEntry
              and the system_log handler above for where these come from). */}
          <h2 style={{ marginTop: '24px' }}>Process Console</h2>
          <div className="log-filters" role="group" aria-label="Filter console by source process">
            {/* BUG-78 fix: this list is independent of PROCESS_SOURCE_COLORS' keys (not derived
                from them), so adding a color there alone would not have surfaced a tab here.
                UI-09: the per-source brand colour is the one thing that stays inline — it is data
                (PROCESS_SOURCE_COLORS), not styling, and CSS has no way to reach it. Everything
                geometric moved to .log-filters. */}
            {['all', 'rust', 'julia', 'python', 'phone_bridge', 'face_recognition', 'mic_listener'].map(src => {
              const active = systemLogFilter === src;
              const tone = PROCESS_SOURCE_COLORS[src] ?? '#8b96a8';
              const count = src === 'all'
                ? systemLogs.length
                : systemLogs.filter(e => e.source === src).length;
              return (
                <button
                  key={src}
                  onClick={() => setSystemLogFilter(src)}
                  aria-pressed={active}
                  title={`${count} line${count === 1 ? '' : 's'} from ${src}`}
                  style={{
                    background: active ? tone : 'transparent',
                    borderColor: tone,
                    color: active ? '#0b0e14' : tone,
                  }}
                >
                  {src === 'all' ? 'All' : src}
                  {/* UI-09: a per-tab count. Without it, an empty console after clicking a tab is
                      ambiguous between "this process logged nothing" and "this process is not
                      running", and those need different responses from the operator. */}
                  <span style={{ opacity: 0.65, marginLeft: 5 }}>{count}</span>
                </button>
              );
            })}
          </div>
          {/* Feature-request addition: severity filter (independent axis from source, above) and
              free-text search. Both combine with the source filter and each other (AND, not OR)
              in the .filter() chain below — "show me ERROR lines from rust containing 'timeout'"
              is a real, useful combination, not three mutually-exclusive views. */}
          <div className="log-filters" role="group" aria-label="Filter console by severity">
            {(['all', 'INFO', 'WARN', 'ERROR'] as const).map(lvl => {
              const active = systemLogLevelFilter === lvl;
              const tone = LOG_LEVEL_COLORS[lvl] ?? '#8b96a8';
              // UI-02 made these counts meaningful for the first time: before `level` was stored,
              // every one of these except INFO was permanently zero.
              const count = lvl === 'all'
                ? systemLogs.length
                : systemLogs.filter(e => (e.level ?? 'INFO') === lvl).length;
              return (
                <button
                  key={lvl}
                  onClick={() => setSystemLogLevelFilter(lvl)}
                  aria-pressed={active}
                  style={{
                    background: active ? tone : 'transparent',
                    borderColor: tone,
                    color: active ? '#0b0e14' : tone,
                  }}
                >
                  {lvl === 'all' ? 'All levels' : lvl}
                  <span style={{ opacity: 0.65, marginLeft: 5 }}>{count}</span>
                </button>
              );
            })}
            <input
              type="text"
              value={systemLogSearch}
              onChange={e => setSystemLogSearch(e.target.value)}
              placeholder="Search log text..."
              aria-label="Search process console"
            />
            {systemLogSearch && (
              <button onClick={() => setSystemLogSearch('')} aria-label="Clear search">
                Clear
              </button>
            )}
          </div>
          {/* UI-03: the tail-follow affordance. Only rendered while the operator has scrolled
              away, so it is an answer to a question they have just created rather than a
              permanently-present control. */}
          {!consoleFollowing && (
            <button
              className="console-jump"
              onClick={() => {
                const el = processConsoleRef.current;
                if (el) el.scrollTop = el.scrollHeight;
                consolePinnedRef.current = true;
                setConsoleFollowing(true);
              }}
            >
              \u2193 Jump to latest
            </button>
          )}
          <div
            className="log-terminal log-terminal--console"
            role="log"
            aria-live="off"
            aria-atomic="false"
            ref={processConsoleRef}
            onScroll={handleConsoleScroll}
          >
            {systemLogs
              .filter(e => systemLogFilter === 'all' || e.source === systemLogFilter)
              .filter(e => systemLogLevelFilter === 'all' || (e.level ?? 'INFO') === systemLogLevelFilter)
              .filter(e => !systemLogSearch ||
                           e.line.toLowerCase().includes(systemLogSearch.toLowerCase()))
              .map(entry => (
                <div
                  key={entry.seq}
                  className="log-entry"
                  style={{ borderLeftColor: LOG_LEVEL_COLORS[entry.level ?? 'INFO'] }}
                >
                  <span style={{ color: PROCESS_SOURCE_COLORS[entry.source] ?? '#888', fontWeight: 600 }}>
                    [{entry.source}]
                  </span>{' '}
                  <span style={{ color: LOG_LEVEL_COLORS[entry.level ?? 'INFO'], fontWeight: 600, fontSize: '0.7rem' }}>
                    {entry.level ?? 'INFO'}
                  </span>{' '}
                  <span style={{ opacity: 0.85 }}>{entry.line}</span>
                </div>
              ))}
            {systemLogs.length === 0 && (
              <div className="log-entry" style={{ opacity: 0.5, fontStyle: 'italic' }}>
                Waiting for process output — Rust/Julia/phone-bridge logs arrive once
                Boot-System.bat's redirected log files have something in them.
              </div>
            )}
          </div>
        </div>
      </aside>
      
      {currentView === 'caregiver' && (
        <div style={{ position: 'fixed', top: 0, left: 0, right: 0, bottom: 0, background: 'rgba(0,0,0,0.95)', zIndex: 500, display: 'flex', flexDirection: 'column', padding: '40px' }}>
          <header style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '30px' }}>
            <div>
              <h1 style={{ color: 'var(--primary-accent)', fontSize: '2.5rem', letterSpacing: '2px', textShadow: '0 0 26px var(--primary-edge)' }}>Caregiver Remote Dashboard</h1>
              <p style={{ color: 'var(--text-secondary)', marginTop: '5px' }}>Secure Encrypted Connection</p>
            </div>
            <button 
              onClick={() => setCurrentView('user')}
              style={{ padding: '12px 24px', background: 'rgba(255, 8, 68, 0.2)', color: 'var(--danger-accent)', border: '1px solid var(--danger-accent)', borderRadius: '4px', cursor: 'pointer', fontSize: '1.2rem', transition: 'all 0.3s' }}
              onMouseOver={(e) => { e.currentTarget.style.background = 'var(--danger-accent)'; e.currentTarget.style.color = '#fff'; }}
              onMouseOut={(e) => { e.currentTarget.style.background = 'rgba(255, 8, 68, 0.2)'; e.currentTarget.style.color = 'var(--danger-accent)'; }}
            >
              Exit Caregiver View
            </button>
          </header>
          <div style={{ display: 'flex', gap: '20px', flex: 1 }}>
            <div className="glass-panel" style={{ flex: 1 }}>
              <h2>Live Telemetry Override</h2>
              <p style={{ marginTop: '20px', color: '#ccc' }}><strong>User Status:</strong> {sosActive ? 'SOS Dispatched' : 'Nominal'}</p>
              <p style={{ color: '#ccc' }}><strong>Battery:</strong> {telemetry.battery.toFixed(1)}%</p>
              <p style={{ color: '#ccc' }}><strong>Current Location:</strong> Living Room (Simulated)</p>
              <p style={{ color: '#ccc' }}><strong>Active Threats:</strong> {telemetry.threats}</p>
              {caregiverActionStatus && (
                <div style={{ marginTop: '10px', padding: '10px', background: '#004400', border: '1px solid #00ff00', borderRadius: '4px', color: '#00ff00' }}>
                  Action Successful: {caregiverActionStatus}
                </div>
              )}
              
              {/* BUG-39 fix: four near-identical inline handlers, each with its own
                  unauthenticated fetch and its own copy of the disable/restore dance that mutated
                  btn.innerText directly (fighting React's rendering). Driven from one authenticated
                  helper and one piece of React state instead. */}
              <div style={{ marginTop: '40px', display: 'flex', flexDirection: 'column', gap: '15px' }}>
                {([
                  { type: 'CAREGIVER_HALT', label: 'Force Halt Assistance', bg: '#d32f2f', fg: '#fff', border: 'none' },
                  { type: 'CAREGIVER_RESUME', label: 'Resume Assistance', bg: '#388e3c', fg: '#fff', border: 'none' },
                  { type: 'CAREGIVER_AUDIO_INIT', label: 'Initiate Two-Way Audio', bg: 'var(--primary-accent)', fg: '#000', border: 'none' },
                  { type: 'CAREGIVER_SAFE_HAVEN_ROUTE', label: 'Trigger Safe Haven Routing', bg: '#333', fg: '#fff', border: '1px solid #555' },
                ] as const).map(action => (
                  <button
                    key={action.type}
                    disabled={pendingAction !== null}
                    aria-busy={pendingAction === action.type}
                    onClick={async () => {
                      setPendingAction(action.type);
                      try {
                        await sendCaregiverAction(action.type);
                      } finally {
                        setPendingAction(null);
                      }
                    }}
                    style={{
                      padding: '15px', background: action.bg, color: action.fg, border: action.border,
                      borderRadius: '8px', cursor: pendingAction ? 'wait' : 'pointer',
                      fontSize: '1.1rem', fontWeight: 'bold',
                      opacity: pendingAction && pendingAction !== action.type ? 0.5 : 1,
                    }}
                  >
                    {pendingAction === action.type ? 'Processing...' : action.label}
                  </button>
                ))}
              </div>
            </div>
            <div className="glass-panel" style={{ flex: 2 }}>
              <h2>Historical Trip Data</h2>
              <div style={{ padding: '20px', background: '#111', borderRadius: '8px', marginTop: '20px', minHeight: '300px' }}>
                <p style={{ color: '#888' }}>Trip history map visualization will render here.</p>
                {debriefData && (
                  <div style={{ marginTop: '20px' }}>
                    <h3 style={{ color: 'var(--primary-accent)' }}>Last Trip Debrief:</h3>
                    <p style={{ color: '#ccc', marginTop: '10px' }}>{debriefData.debrief}</p>
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
      
      {showDebrief && debriefData && (
        <div role="dialog" aria-modal="true" aria-labelledby="debrief-title" style={{ position: 'fixed', top: 0, left: 0, right: 0, bottom: 0, background: 'rgba(0,0,0,0.8)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 1000, backdropFilter: 'blur(5px)' }}>
          <div className="glass-panel" style={{ width: '80%', maxWidth: '600px', padding: '30px', maxHeight: '80vh', overflowY: 'auto' }}>
            <h2 id="debrief-title" style={{ color: 'var(--primary-accent)', marginBottom: '15px' }}>Trip Debriefing</h2>
            <p style={{ fontSize: '1.1rem', lineHeight: '1.6', marginBottom: '20px' }}>
              {debriefData.debrief}
            </p>
            
            <h3 style={{ marginBottom: '10px', color: '#888' }}>Generalized Learnings</h3>
            <ul style={{ marginBottom: '20px', paddingLeft: '20px', color: '#ddd' }}>
              {debriefData.wisdom?.generalized_learnings?.map((l: string, i: number) => (
                <li key={i} style={{ marginBottom: '8px' }}>{l}</li>
              ))}
            </ul>
            
            <h3 style={{ marginBottom: '10px', color: '#888' }}>High Risk Zones</h3>
            <ul style={{ marginBottom: '20px', paddingLeft: '20px' }}>
              {debriefData.wisdom?.high_risk_zones?.map((z: string, i: number) => (
                <li key={i} style={{ marginBottom: '8px', color: '#ff4444' }}>{z}</li>
              ))}
            </ul>
            
            <button 
              onClick={() => setShowDebrief(false)}
              style={{ width: '100%', padding: '12px', background: '#333', color: '#fff', border: '1px solid #555', borderRadius: '4px', cursor: 'pointer', marginTop: '10px' }}
            >
              Close
            </button>
          </div>
        </div>
      )}

      {sosActive && (
        <div role="alertdialog" aria-modal="true" aria-labelledby="sos-title" aria-describedby="sos-desc" style={{ position: 'fixed', top: 0, left: 0, right: 0, bottom: 0, background: 'rgba(20, 0, 0, 0.95)', backdropFilter: 'blur(10px)', display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', zIndex: 9999, border: '5px solid var(--danger-accent)', boxShadow: 'inset 0 0 100px var(--danger-glow)' }}>
          <div style={{ animation: 'pulse 1s infinite alternate', textAlign: 'center' }}>
            <h1 id="sos-title" style={{ fontSize: '5rem', color: 'var(--danger-accent)', textTransform: 'uppercase', letterSpacing: '8px', textShadow: '0 0 30px var(--danger-accent)' }}>
              CRITICAL SYSTEM FAILURE
            </h1>
            <h2 id="sos-desc" style={{ fontSize: '2.5rem', color: '#fff', marginTop: '20px' }}>
              GUARDIAN ANGEL SOS DISPATCHED
            </h2>
          </div>
          <p style={{ fontSize: '1.2rem', color: '#fff', marginTop: '20px', maxWidth: '600px', textAlign: 'center' }}>
            AI Confidence has dropped below critical thresholds. Remote human guide connection established. Please stand by for audio instructions.
          </p>
          <button 
            onClick={() => setSosActive(false)}
            style={{ marginTop: '40px', padding: '15px 30px', background: 'transparent', color: '#fff', border: '2px solid #fff', borderRadius: '4px', cursor: 'pointer', fontSize: '1.2rem' }}
          >
            Override & Dismiss
          </button>
        </div>
      )}
    </div>
  );
}

export default App;
