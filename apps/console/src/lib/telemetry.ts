/**
 * The telemetry link: socket lifecycle, reconnect, token rejection, and the
 * translation of `/ws/telemetry` messages into dashboard state.
 *
 * All of this used to live inside a 165-line `useEffect` in App.tsx, which meant
 * none of it was reachable through any interface. Verifying the redesign needed a
 * throwaway harness that mounted the whole app and stubbed `window.WebSocket`;
 * that harness is now the `createSocket` seam, and the behaviour behind it is
 * ordinary TypeScript with ordinary tests.
 *
 * Deliberately free of React: the reducer is pure and the client takes a socket
 * factory, so the whole protocol can be exercised without rendering anything.
 */

import { telemetrySocketUrl } from './api';
import {
  EMPTY_TELEMETRY,
  type CognitiveAgent,
  type CriticalAlert,
  type Detection,
  type FaceMatch,
  type LinkState,
  type LogEntry,
  type Severity,
  type Telemetry,
} from './types';

/** How many reasoning-trail rows to retain. */
export const LOG_CAP = 60;

/** Backoff before re-dialling a dropped socket. */
export const RECONNECT_DELAY_MS = 3000;

export const EMPTY_FACE: FaceMatch = {
  state: null,
  name: null,
  intro_text: null,
  score: null,
  pid: null,
};

/* -------------------------------------------------------------------------
   State
   ------------------------------------------------------------------------- */

export interface LiveState {
  telemetry: Telemetry;
  agents: CognitiveAgent[];
  videoFrame: string | null;
  faceMatch: FaceMatch;
  criticalAlert: CriticalAlert | null;
  /** Wall-clock ms of the first SOS dispatch this session, or null. */
  sosSince: number | null;
  logs: LogEntry[];
  link: LinkState;
  error: string | null;
}

export function initialLiveState(seedLogs: LogEntry[] = []): LiveState {
  return {
    telemetry: EMPTY_TELEMETRY,
    agents: [],
    videoFrame: null,
    faceMatch: EMPTY_FACE,
    criticalAlert: null,
    sosSince: null,
    logs: seedLogs,
    link: 'connecting',
    error: null,
  };
}

/* -------------------------------------------------------------------------
   Events — what the client emits, and the only thing the reducer understands
   ------------------------------------------------------------------------- */

export type TelemetryEvent =
  | { kind: 'link'; link: LinkState; error: string | null }
  | { kind: 'log'; severity: Severity; text: string }
  | { kind: 'frame'; url: string }
  | { kind: 'message'; raw: unknown };

/* -------------------------------------------------------------------------
   Reducer — pure
   ------------------------------------------------------------------------- */

export function reduce(state: LiveState, event: TelemetryEvent, now = Date.now()): LiveState {
  switch (event.kind) {
    case 'link':
      return { ...state, link: event.link, error: event.error };
    case 'log':
      return { ...state, logs: appendLog(state.logs, event.severity, event.text, now) };
    case 'frame':
      return { ...state, videoFrame: event.url };
    case 'message':
      return applyMessage(state, event.raw, now);
  }
}

export function appendLog(
  logs: LogEntry[],
  type: Severity,
  text: string,
  now = Date.now(),
): LogEntry[] {
  const next = [...logs, { id: now + Math.random(), type, text, at: now }];
  return next.length > LOG_CAP ? next.slice(next.length - LOG_CAP) : next;
}

function applyMessage(state: LiveState, raw: unknown, now: number): LiveState {
  if (!raw || typeof raw !== 'object') return state;
  const message = raw as Record<string, unknown>;

  if (message.type === 'video_frame') {
    if (typeof message.data !== 'string' || !message.data) return state;
    return { ...state, videoFrame: `data:image/jpeg;base64,${message.data}` };
  }

  if (message.type === 'spatial_snapshot') {
    const snap = message.data as Record<string, unknown> | undefined;
    const count = snap && Array.isArray(snap.objects) ? snap.objects.length : state.telemetry.spatialObjects;
    return { ...state, telemetry: { ...state.telemetry, spatialObjects: count } };
  }

  if (message.type === 'governance_alert') {
    if (message.action === 'SOS_DISPATCH') {
      return {
        ...state,
        sosSince: state.sosSince ?? now,
        logs: appendLog(
          state.logs,
          'critical',
          'Governance guardian: AI confidence critical. SOS dispatched.',
          now,
        ),
        criticalAlert: {
          id: now,
          severity: 'critical',
          message: 'Governance guardian dispatched an SOS.',
          at: now,
        },
      };
    }
    if (message.action === 'THROTTLE') {
      const keepCritical = state.criticalAlert?.severity === 'critical';
      return {
        ...state,
        logs: appendLog(
          state.logs,
          'warning',
          'Governance watchdog: thermal high. Throttling the vision engine.',
          now,
        ),
        criticalAlert: keepCritical
          ? state.criticalAlert
          : {
              id: now,
              severity: 'warning',
              message: 'Governance override — vision throttled, device warm.',
              at: now,
            },
      };
    }
    return state;
  }

  if (message.type === 'adl_alert') {
    const isCritical = message.severity === 'critical';
    const text = String(message.message ?? '');
    const keepExistingCritical = !isCritical && state.criticalAlert?.severity === 'critical';
    return {
      ...state,
      logs: appendLog(state.logs, isCritical ? 'critical' : 'warning', text, now),
      criticalAlert: keepExistingCritical
        ? state.criticalAlert
        : {
            id: now,
            severity: isCritical ? 'critical' : 'warning',
            message: text,
            at: now,
          },
    };
  }

  if (message.type === 'telemetry' && message.data && typeof message.data === 'object') {
    return applyTelemetry(state, message.data as Record<string, unknown>, now);
  }

  return state;
}

function applyTelemetry(
  state: LiveState,
  data: Record<string, unknown>,
  now: number,
): LiveState {
  // A pipeline fault packet carries fault status without wiping prior metrics.
  if (data.pipeline_fault) {
    const detail = String(data.detail ?? 'unknown');
    return {
      ...state,
      telemetry: { ...state.telemetry, pipelineFault: detail, updatedAt: now },
      criticalAlert: {
        id: now,
        severity: 'critical',
        message: `Vision pipeline fault: ${detail}`,
        at: now,
      },
      logs: appendLog(
        state.logs,
        'critical',
        `Frame pipeline fault: ${detail}`,
        now,
      ),
    };
  }

  const physics = data.julia_physics as Record<string, unknown> | undefined;
  const hasThreat = Boolean(physics?.critical_threat_flag);

  let logs = state.logs;
  if (hasThreat) {
    const ttc = Number(physics?.ttc_seconds);
    logs = appendLog(
      logs,
      'critical',
      `Collision imminent. Time to collision ${
        Number.isFinite(ttc) ? ttc.toFixed(2) : '?'
      } s.`,
      now,
    );
  } else if (data.label && String(data.label) !== state.telemetry.lastLabel) {
    logs = appendLog(logs, 'info', `Object detected: ${data.label}`, now);
  }

  const rawMotion = data.motion_state;
  const normalizedMotion =
    typeof rawMotion === 'string'
      ? rawMotion
      : rawMotion && typeof rawMotion === 'object' && typeof (rawMotion as Record<string, unknown>).state === 'string'
        ? String((rawMotion as Record<string, unknown>).state)
        : state.telemetry.motionState;

  const spatialBlock = data.spatial as Record<string, unknown> | undefined;
  const spatialCount =
    spatialBlock && Array.isArray(spatialBlock.objects)
      ? spatialBlock.objects.length
      : state.telemetry.spatialObjects;

  const rawBattSrc = data.battery_source;
  const batterySource: Telemetry['batterySource'] =
    rawBattSrc === 'phone' || rawBattSrc === 'laptop'
      ? rawBattSrc
      : state.telemetry.batterySource;

  const isRealFrame =
    Array.isArray(data.detections) ||
    typeof data.frame_age_ms === 'number';

  const prev = state.telemetry;
  const telemetry: Telemetry = {
    ...prev,
    fps: numberOr(data.fps, prev.fps),
    latency: numberOr(data.latency, prev.latency),
    battery: numberOr(data.battery, prev.battery),
    batterySource,
    cognitiveLoad: numberOr(data.cognitive_load, prev.cognitiveLoad),
    frameAgeMs: numberOr(data.frame_age_ms, prev.frameAgeMs),
    visionSource: (data.vision_source as string | undefined) ?? prev.visionSource,
    intrinsicsDerived:
      data.intrinsics_derived === undefined
        ? prev.intrinsicsDerived
        : Boolean(data.intrinsics_derived),
    activeThreat: hasThreat,
    threatEvents: hasThreat && !prev.activeThreat ? prev.threatEvents + 1 : prev.threatEvents,
    detections: data.detections !== undefined ? readDetections(data.detections) : prev.detections,
    frameWidth: numberOr(data.frame_width, prev.frameWidth),
    frameHeight: numberOr(data.frame_height, prev.frameHeight),
    lastLabel: (data.label as string | undefined) ?? prev.lastLabel,
    updatedAt: now,
    motionState: normalizedMotion,
    pipelineFault: isRealFrame ? null : prev.pipelineFault,
    spatialObjects: spatialCount,
  };

  const agents = data.cognitive_agents && typeof data.cognitive_agents === 'object'
    ? (Object.values(data.cognitive_agents as object).filter(
        (a): a is CognitiveAgent =>
          Boolean(a && typeof a === 'object' && typeof (a as CognitiveAgent).name === 'string'),
      ))
    : state.agents;

  // Read only if the backend actually sends it. main.py's current telemetry payload
  // does not carry a face_recognition block, so this stays inactive rather than
  // inventing a state for the panel.
  const fr = data.face_recognition as Record<string, unknown> | undefined;
  const faceMatch: FaceMatch = fr
    ? {
        state: (fr.state as FaceMatch['state']) ?? null,
        name: (fr.name as string | null) ?? null,
        intro_text: (fr.intro_text as string | null) ?? null,
        score: (fr.score as number | null) ?? null,
        pid: (fr.pid as string | null) ?? null,
      }
    : state.faceMatch;

  return { ...state, telemetry, agents, faceMatch, logs };
}

/* -------------------------------------------------------------------------
   Client — owns the socket, never the state
   ------------------------------------------------------------------------- */

/** The minimum of WebSocket this client uses. Lets a test supply a plain object. */
export interface TelemetrySocket {
  binaryType?: BinaryType;
  onopen: ((ev: unknown) => void) | null;
  onclose: ((ev: { code?: number }) => void) | null;
  onerror: ((ev: unknown) => void) | null;
  onmessage: ((ev: { data: unknown }) => void) | null;
  close(): void;
}

export interface TelemetryClientOptions {
  createSocket?: () => TelemetrySocket;
  onEvent: (event: TelemetryEvent) => void;
  /** Called when the backend rejects the token; the caller returns to the gate. */
  onRejected: () => void;
  setTimeoutFn?: typeof setTimeout;
  clearTimeoutFn?: typeof clearTimeout;
}

export interface TelemetryClient {
  stop: () => void;
}

/**
 * Connect, and keep connecting.
 *
 * BUG-37, preserved: the socket must carry `?token=`, or main.py closes it with
 * WS_1008_POLICY_VIOLATION immediately.
 * BUG-40, preserved: a single backend restart must not leave the caregiver view
 * permanently dead with no indication.
 */
export function startTelemetryClient(options: TelemetryClientOptions): TelemetryClient {
  const {
    createSocket = () => new WebSocket(telemetrySocketUrl()) as unknown as TelemetrySocket,
    onEvent,
    onRejected,
    setTimeoutFn = setTimeout,
    clearTimeoutFn = clearTimeout,
  } = options;

  let stopped = false;
  let socket: TelemetrySocket | null = null;
  let retry: ReturnType<typeof setTimeout> | null = null;
  let retryAttempt = 0;
  const blobUrls: string[] = [];

  const trackAndPruneBlobUrl = (nextUrl: string) => {
    blobUrls.push(nextUrl);
    // Keep the 2 most recent URLs alive so React/browser decode never hits a revoked URL.
    while (blobUrls.length > 2) {
      const old = blobUrls.shift();
      if (old && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(old);
      }
    }
  };

  const revokeAllFrames = () => {
    while (blobUrls.length > 0) {
      const old = blobUrls.shift();
      if (old && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(old);
      }
    }
  };

  const scheduleReconnect = () => {
    if (stopped || retry !== null) return;
    const delay = Math.min(30_000, RECONNECT_DELAY_MS * Math.pow(1.5, Math.min(retryAttempt, 6)));
    retryAttempt += 1;
    retry = setTimeoutFn(() => {
      retry = null;
      connect();
    }, delay);
  };

  const connect = () => {
    if (stopped) return;
    onEvent({ kind: 'link', link: 'connecting', error: null });

    let ws: TelemetrySocket;
    try {
      ws = createSocket();
      try {
        ws.binaryType = 'blob';
      } catch {
        // Test fakes may not need binaryType setter.
      }
    } catch {
      onEvent({ kind: 'link', link: 'retrying', error: 'Telemetry stream error.' });
      scheduleReconnect();
      return;
    }
    socket = ws;

    ws.onopen = () => {
      retryAttempt = 0;
      onEvent({ kind: 'link', link: 'live', error: null });
      onEvent({ kind: 'log', severity: 'success', text: 'Telemetry stream connected.' });
    };

    ws.onclose = (ev) => {
      if (stopped) return;
      if (ev?.code === 1008) {
        if (retry !== null) {
          clearTimeoutFn(retry);
          retry = null;
        }
        onEvent({
          kind: 'link',
          link: 'rejected',
          error: 'Telemetry rejected: invalid or missing DASHBOARD_API_KEY.',
        });
        onRejected();
        return;
      }
      onEvent({
        kind: 'link',
        link: 'retrying',
        error: 'Telemetry stream lost. Reconnecting…',
      });
      scheduleReconnect();
    };

    ws.onerror = () => {
      onEvent({ kind: 'link', link: 'retrying', error: 'Telemetry stream error.' });
    };

    ws.onmessage = (event) => {
      // VIDEO-06: Binary frames carry raw JPEG bytes directly rather than base64-in-JSON.
      const payload = event.data;
      if (typeof payload !== 'string') {
        if (typeof Blob !== 'undefined' && payload instanceof Blob) {
          const nextUrl = URL.createObjectURL(payload);
          trackAndPruneBlobUrl(nextUrl);
          onEvent({ kind: 'frame', url: nextUrl });
        } else if (payload instanceof ArrayBuffer && typeof Blob !== 'undefined') {
          const nextUrl = URL.createObjectURL(new Blob([payload], { type: 'image/jpeg' }));
          trackAndPruneBlobUrl(nextUrl);
          onEvent({ kind: 'frame', url: nextUrl });
        }
        return;
      }
      try {
        onEvent({ kind: 'message', raw: JSON.parse(payload) });
      } catch (e) {
        console.error('Error parsing WebSocket message', e);
      }
    };
  };

  connect();

  return {
    stop() {
      stopped = true;
      if (retry !== null) {
        clearTimeoutFn(retry);
        retry = null;
      }
      revokeAllFrames();
      socket?.close();
    },
  };
}

/* ---------------------------------------------------------------- utilities */

export function numberOr(value: unknown, fallback: number | null): number | null {
  const n = typeof value === 'number' ? value : Number(value);
  return value === undefined || value === null || !Number.isFinite(n) ? fallback : n;
}

/** Detections are drawn only when every field they need is really present. */
export function readDetections(raw: unknown): Detection[] {
  if (!Array.isArray(raw)) return [];
  const out: Detection[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const d = item as Record<string, unknown>;
    const x = Number(d.x);
    const y = Number(d.y);
    const width = Number(d.width);
    const height = Number(d.height);
    if (![x, y, width, height].every(Number.isFinite)) continue;
    if (width <= 0 || height <= 0) continue;
    const depth = Number(d.depth_m);
    out.push({
      label: String(d.label ?? 'object'),
      x,
      y,
      width,
      height,
      depth_m: Number.isFinite(depth) && depth > 0 ? depth : null,
      hazard_level: Number.isFinite(Number(d.hazard_level)) ? Number(d.hazard_level) : 0,
      depth_is_relative: d.depth_is_relative === true,
      depth_is_trustworthy:
        d.depth_is_trustworthy === undefined ? undefined : Boolean(d.depth_is_trustworthy),
    });
  }
  return out;
}
