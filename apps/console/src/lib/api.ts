/**
 * The single place this dashboard talks to python_engine/main.py.
 *
 * BUG-37 fix, preserved through the 2026-08-21 redesign: every REST route in
 * main.py is guarded by `Depends(verify_api_key)` (HTTP Bearer) and both WS
 * routes close with WS_1008_POLICY_VIOLATION without a matching
 * DASHBOARD_API_KEY. Auth is centralised here so no call site can forget it.
 */

export const API_BASE = import.meta.env.VITE_API_BASE ?? 'http://127.0.0.1:8000';
export const WS_BASE = API_BASE.replace(/^http/, 'ws');

export function getApiKey(): string {
  // Operator-entered key in AuthGate always takes precedence for the active browser tab,
  // falling back to an explicitly configured build-time VITE_DASHBOARD_API_KEY if non-empty.
  const sessionKey = (sessionStorage.getItem('dashboardApiKey') ?? '').trim();
  if (sessionKey) return sessionKey;
  return ((import.meta.env.VITE_DASHBOARD_API_KEY as string | undefined) ?? '').trim();
}

export function setApiKey(key: string): void {
  sessionStorage.setItem('dashboardApiKey', key);
}

export function clearApiKey(): void {
  sessionStorage.removeItem('dashboardApiKey');
}

export async function apiFetch(
  path: string,
  init: RequestInit = {},
): Promise<Response> {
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

export function telemetrySocketUrl(): string {
  return `${WS_BASE}/ws/telemetry?token=${encodeURIComponent(getApiKey())}`;
}

/** Human-readable failure text for anything thrown out of `apiFetch`. */
export function describeError(e: unknown): string {
  if (e instanceof Error) {
    // A bare "Failed to fetch" tells a caregiver nothing actionable.
    if (e.message === 'Failed to fetch') {
      return `No response from the orchestrator at ${API_BASE}. Is python_engine/main.py running?`;
    }
    return e.message;
  }
  return String(e);
}
