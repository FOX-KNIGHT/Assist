/** Formatting helpers. A value the backend has not sent renders as an em dash. */

export const NO_VALUE = '—';

export function fmtInt(v: number | null | undefined): string {
  return v === null || v === undefined || !Number.isFinite(v)
    ? NO_VALUE
    : String(Math.round(v));
}

export function fmtFixed(
  v: number | null | undefined,
  digits: number,
): string {
  return v === null || v === undefined || !Number.isFinite(v)
    ? NO_VALUE
    : v.toFixed(digits);
}

/** HH:MM in the caregiver's own locale clock — the trail is read, not parsed. */
export function fmtClock(at: number): string {
  return new Date(at).toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}

/** "40 s", "4 min", "2 h" — compact enough for the status spine subline. */
export function fmtAgo(at: number | null, now: number): string {
  if (at === null) return NO_VALUE;
  const s = Math.max(0, Math.round((now - at) / 1000));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  return `${Math.floor(s / 3600)} h`;
}

/** mm:ss, for the SOS elapsed timer. */
export function fmtElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const m = String(Math.floor(total / 60)).padStart(2, '0');
  const s = String(total % 60).padStart(2, '0');
  return `${m}:${s}`;
}

export function truncate(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, max - 1).trimEnd()}…`;
}
