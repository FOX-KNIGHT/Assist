/**
 * Shapes the dashboard receives from services/orchestrator/main.py.
 *
 * Everything the backend can omit is optional or nullable here, and the UI
 * renders an em dash for anything it has not actually been told. A seeded
 * placeholder that looks like a real reading is the one thing this dashboard
 * must never do — see the honesty convention in CLAUDE.md.
 */

export type Severity = 'info' | 'success' | 'warning' | 'critical';

export interface LogEntry {
  id: number;
  type: Severity;
  text: string;
  /** Wall-clock ms when the row was appended; rendered as HH:MM in the trail. */
  at: number;
}

export interface CognitiveAgent {
  name: string;
  status: string;
  state: 'active' | 'warning' | 'idle' | '';
}

/** One C++ detection, in the pixel space of the frame it was measured on. */
export interface Detection {
  label: string;
  x: number;
  y: number;
  width: number;
  height: number;
  depth_m: number | null;
  hazard_level: number;
  depth_is_relative?: boolean;
  depth_is_trustworthy?: boolean;
}

export interface Telemetry {
  /** null until the first telemetry frame arrives. Never seeded. */
  fps: number | null;
  latency: number | null;
  battery: number | null;
  batterySource: 'phone' | 'laptop' | null;
  cognitiveLoad: number | null;
  frameAgeMs: number | null;
  visionSource: string | null;
  intrinsicsDerived: boolean | null;
  /** Whether the most recent frame carried a critical collision flag. */
  activeThreat: boolean;
  /** Monotonic count of critical threat events seen this session. */
  threatEvents: number;
  detections: Detection[];
  frameWidth: number | null;
  frameHeight: number | null;
  lastLabel: string | null;
  /** Wall-clock ms of the most recent telemetry message, or null. */
  updatedAt: number | null;
  /** Normalized posture/activity label (`walking` | `stopping` | `standing` | `sitting` | `unknown`). */
  motionState: string | null;
  /** Pipeline fault detail if the vision frame handler degraded. */
  pipelineFault: string | null;
  /** Number of tracked spatial objects in current snapshot, if present. */
  spatialObjects: number | null;
}

export const EMPTY_TELEMETRY: Telemetry = {
  fps: null,
  latency: null,
  battery: null,
  batterySource: null,
  cognitiveLoad: null,
  frameAgeMs: null,
  visionSource: null,
  intrinsicsDerived: null,
  activeThreat: false,
  threatEvents: 0,
  detections: [],
  frameWidth: null,
  frameHeight: null,
  lastLabel: null,
  updatedAt: null,
  motionState: null,
  pipelineFault: null,
  spatialObjects: null,
};

export interface FaceMatch {
  state: 'known' | 'seen' | 'unknown' | null;
  name: string | null;
  intro_text: string | null;
  score: number | null;
  /**
   * Gallery id, needed to call POST /api/face/approve/{pid}.
   *
   * The telemetry payload main.py builds today does not carry a
   * `face_recognition` block at all, so in the current build this stays null
   * and the approve control is not offered. It is read rather than assumed so
   * that the panel becomes correct the moment the backend does send it.
   */
  pid: string | null;
}

export interface DebriefData {
  debrief: string;
  wisdom?: {
    generalized_learnings?: string[];
    high_risk_zones?: string[];
  };
}

/** The payload of /api/honesty_status, which is features.json verbatim. */
export interface HonestyFeatures {
  referenced?: number;
  total_blueprint_features?: number;
  software_referenced?: number;
  hardware_referenced?: number;
  missing?: string[];
}

/** A governance or ADL alert. These, and only these, are announced assertively. */
export interface CriticalAlert {
  id: number;
  severity: 'warning' | 'critical';
  message: string;
  at: number;
}

export type LinkState = 'connecting' | 'live' | 'retrying' | 'rejected';
