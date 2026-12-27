/**
 * The single place this dashboard talks to services/orchestrator/main.py.
 *
 * Every REST route is guarded by `Depends(verify_api_key)` (HTTP Bearer) and
 * WebSocket routes close with WS_1008_POLICY_VIOLATION without a matching
 * DASHBOARD_API_KEY. Auth and HTTP status validation are centralised here.
 */

const rawBase = (import.meta.env.VITE_API_BASE as string | undefined) ?? 'http://127.0.0.1:8000';
export const API_BASE = rawBase.trim().replace(/\/+$/, '');

function deriveWsBase(base: string): string {
  if (!base) {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    return `${proto}//${window.location.host}`;
  }
  if (base.startsWith('/')) {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    return `${proto}//${window.location.host}${base}`;
  }
  return base.replace(/^http/i, 'ws');
}

export const WS_BASE = deriveWsBase(API_BASE);

if (import.meta.env.PROD && ((import.meta.env.VITE_DASHBOARD_API_KEY as string | undefined) ?? '').trim()) {
  console.warn(
    '[Console Security] VITE_DASHBOARD_API_KEY is bundled into a production build. ' +
      'Prefer leaving it blank and entering credentials in AuthGate.',
  );
}

let onUnauthorizedHandler: (() => void) | null = null;

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  onUnauthorizedHandler = handler;
}

export function getApiKey(): string {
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
  const normalizedPath = path.startsWith('/') ? path : `/${path}`;
  const res = await fetch(`${API_BASE}${normalizedPath}`, {
    ...init,
    headers: {
      ...(init.headers ?? {}),
      ...(key ? { Authorization: `Bearer ${key}` } : {}),
    },
  });
  if (res.status === 403 || res.status === 401) {
    onUnauthorizedHandler?.();
    throw new Error('Authentication rejected by backend. Check DASHBOARD_API_KEY.');
  }
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = (await res.json()) as { detail?: unknown; message?: unknown };
      if (typeof body?.detail === 'string') detail = `${detail}: ${body.detail}`;
      else if (typeof body?.message === 'string') detail = `${detail}: ${body.message}`;
    } catch {
      // Ignore non-JSON error body
    }
    throw new Error(detail);
  }
  return res;
}

export function telemetrySocketUrl(): string {
  return `${WS_BASE}/ws/telemetry?token=${encodeURIComponent(getApiKey())}`;
}

export function describeError(e: unknown): string {
  if (e instanceof Error) {
    if (e.message === 'Failed to fetch') {
      const target = API_BASE || window.location.origin;
      return `No response from the orchestrator at ${target}. Is services/orchestrator/run_server.py running?`;
    }
    return e.message;
  }
  return String(e);
}
