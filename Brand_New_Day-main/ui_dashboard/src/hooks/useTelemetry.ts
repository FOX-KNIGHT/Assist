/**
 * React binding for the telemetry link. Thin by design: the protocol, the
 * reconnect policy and the state transitions all live in `lib/telemetry.ts`,
 * where they can be tested without rendering anything.
 */

import { useCallback, useEffect, useReducer } from 'react';
import type { LogEntry, Severity } from '../lib/types';
import {
  EMPTY_FACE,
  initialLiveState,
  reduce,
  startTelemetryClient,
  type LiveState,
  type TelemetryEvent,
  type TelemetrySocket,
} from '../lib/telemetry';

/** Local edits the caregiver makes to live state, alongside the socket's events. */
type LocalAction =
  | { kind: 'dismiss-alert' }
  | { kind: 'dismiss-sos' }
  | { kind: 'clear-face' }
  | { kind: 'approve-face' };

type Action = TelemetryEvent | LocalAction;

function rootReducer(state: LiveState, action: Action): LiveState {
  switch (action.kind) {
    case 'dismiss-alert':
      return { ...state, criticalAlert: null };
    case 'dismiss-sos':
      return { ...state, sosSince: null };
    case 'clear-face':
      return { ...state, faceMatch: EMPTY_FACE };
    case 'approve-face':
      return { ...state, faceMatch: { ...state.faceMatch, state: 'known' } };
    default:
      return reduce(state, action);
  }
}

export interface UseTelemetryOptions {
  enabled: boolean;
  /** Called when the backend rejects the token, so the caller can return to the gate. */
  onRejected: () => void;
  /** The seam. Real socket in the app, a fake in tests. */
  createSocket?: () => TelemetrySocket;
  seedLogs?: LogEntry[];
}

export interface TelemetryHandle extends LiveState {
  appendLog: (severity: Severity, text: string) => void;
  dismissAlert: () => void;
  dismissSos: () => void;
  clearFace: () => void;
  markFaceApproved: () => void;
}

export function useTelemetry({
  enabled,
  onRejected,
  createSocket,
  seedLogs,
}: UseTelemetryOptions): TelemetryHandle {
  const [state, dispatch] = useReducer(
    rootReducer,
    seedLogs,
    (logs) => initialLiveState(logs ?? []),
  );

  useEffect(() => {
    if (!enabled) return;
    const client = startTelemetryClient({
      createSocket,
      onEvent: dispatch,
      onRejected,
    });
    return () => client.stop();
    // `onRejected` and `createSocket` are stable for this surface; re-running on
    // every render would tear the socket down between frames.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled]);

  const appendLog = useCallback((severity: Severity, text: string) => {
    dispatch({ kind: 'log', severity, text });
  }, []);

  return {
    ...state,
    appendLog,
    dismissAlert: useCallback(() => dispatch({ kind: 'dismiss-alert' }), []),
    dismissSos: useCallback(() => dispatch({ kind: 'dismiss-sos' }), []),
    clearFace: useCallback(() => dispatch({ kind: 'clear-face' }), []),
    markFaceApproved: useCallback(() => dispatch({ kind: 'approve-face' }), []),
  };
}
