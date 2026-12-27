/**
 * The status spine's one sentence of truth.
 *
 * This is deliberately a pure function of everything the dashboard knows, in a
 * fixed precedence order, rather than a pile of conditionals inside JSX. The
 * spine is the element a caregiver reads from across the room, and the whole
 * point of the redesign is that "calm" and "emergency" must never render alike.
 *
 * Precedence, worst first: a rejected link, a critical governance/ADL alert, a
 * live collision flag, a lost link, a governance warning, a caregiver hold, and
 * only then nominal. "Unknown" is a real state and is never dressed as calm — a
 * dashboard that has heard nothing must say so.
 */

import type { IconName } from '../components/Icon';
import type { CriticalAlert, LinkState, Telemetry } from './types';
import { fmtAgo, truncate } from './format';

/** An alert message is a sentence. A heading is not, so the full stop goes. */
function asHeading(message: string): string {
  return truncate(message.trim().replace(/[.\s]+$/, ''), 64);
}

export type SpineTone = 'nominal' | 'caution' | 'hazard' | 'unknown';

export interface SpineState {
  tone: SpineTone;
  icon: IconName;
  heading: string;
  sub: string;
}

export interface SpineInput {
  link: LinkState;
  telemetry: Telemetry;
  assistancePaused: boolean;
  alert: CriticalAlert | null;
  plannerStatus: string | null;
  lastEventAt: number | null;
  now: number;
}

export const STALE_AFTER_MS = 8000;

export function deriveSpine({
  link,
  telemetry,
  assistancePaused,
  alert,
  plannerStatus,
  lastEventAt,
  now,
}: SpineInput): SpineState {
  if (link === 'rejected') {
    return {
      tone: 'unknown',
      icon: 'link-off',
      heading: 'Telemetry link rejected',
      sub: 'The orchestrator refused this key. Assistance may still be running on the device — this screen cannot see it.',
    };
  }

  if (alert?.severity === 'critical') {
    return {
      tone: 'hazard',
      icon: 'alert-triangle',
      heading: asHeading(alert.message),
      sub: `Raised ${sinceText(alert.at, now)}. Critical guidance is still speaking to the user.`,
    };
  }

  if (link === 'retrying') {
    return {
      tone: 'caution',
      icon: 'link-off',
      heading: 'Telemetry link lost',
      sub: 'Reconnecting. The assistant keeps running on the device; this screen is blind until the link returns.',
    };
  }

  if (link === 'connecting' || telemetry.updatedAt === null) {
    return {
      tone: 'unknown',
      icon: 'history',
      heading: 'Awaiting telemetry',
      sub: 'Connected to the orchestrator. No telemetry frame has arrived yet.',
    };
  }

  if (now - telemetry.updatedAt > STALE_AFTER_MS) {
    return {
      tone: 'caution',
      icon: 'history',
      heading: 'Telemetry stale',
      sub: `No telemetry frame received for ${fmtAgo(telemetry.updatedAt, now)}. Displayed vitals are frozen.`,
    };
  }

  if (telemetry.activeThreat) {
    return {
      tone: 'hazard',
      icon: 'alert-triangle',
      heading: 'Hazard — collision imminent',
      sub: 'Physics reported a critical time-to-collision on the most recent frame.',
    };
  }

  if (alert?.severity === 'warning') {
    return {
      tone: 'caution',
      icon: 'shield-alert',
      heading: asHeading(alert.message),
      sub: 'The safety governor acted independently. Assistance is still running.',
    };
  }

  if (assistancePaused) {
    return {
      tone: 'caution',
      icon: 'pause-circle',
      heading: 'Caregiver hold — routine guidance paused',
      sub: 'You paused routine guidance. Critical alerts still reach the user.',
    };
  }

  const objective = plannerStatus ? truncate(plannerStatus, 42) : null;
  return {
    tone: 'nominal',
    icon: 'check-circle',
    heading: objective ? `Nominal — ${objective}` : 'Nominal',
    sub: `No hazards detected. Last reasoning entry ${sinceText(lastEventAt, now)}.`,
  };
}

/** "just now" beats "0 s ago", which reads like a broken clock. */
function sinceText(at: number | null, now: number): string {
  if (at === null) return 'at an unknown time';
  return now - at < 5000 ? 'just now' : `${fmtAgo(at, now)} ago`;
}
