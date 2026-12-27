/**
 * The telemetry link's behaviour — the dashboard's first behavioural tests.
 *
 * Until this module was extracted, none of it was reachable through any
 * interface: reconnect, token rejection, threat counting and the honesty rules
 * all lived inside a 165-line effect in App.tsx, and verifying them meant
 * mounting the whole app and stubbing `window.WebSocket`.
 */

import { describe, expect, it, vi } from 'vitest';
import {
  LOG_CAP,
  RECONNECT_DELAY_MS,
  appendLog,
  initialLiveState,
  numberOr,
  readDetections,
  reduce,
  startTelemetryClient,
  type LiveState,
  type TelemetryEvent,
  type TelemetrySocket,
} from './telemetry';

const T0 = 1_700_000_000_000;

function feed(state: LiveState, message: unknown, now = T0): LiveState {
  return reduce(state, { kind: 'message', raw: message }, now);
}

function telemetryMessage(data: Record<string, unknown>) {
  return { type: 'telemetry', data };
}

/* ---------------------------------------------------------------- honesty */

describe('nothing is seeded', () => {
  it('starts with every reading unknown', () => {
    const s = initialLiveState();
    expect(s.telemetry.fps).toBeNull();
    expect(s.telemetry.latency).toBeNull();
    expect(s.telemetry.battery).toBeNull();
    expect(s.telemetry.cognitiveLoad).toBeNull();
    expect(s.telemetry.updatedAt).toBeNull();
  });

  it('keeps a reading unknown when the backend omits it', () => {
    // The heartbeat packet carries fps/latency/battery but never cognitive_load.
    const s = feed(initialLiveState(), telemetryMessage({ fps: 30, latency: 33 }));
    expect(s.telemetry.fps).toBe(30);
    expect(s.telemetry.cognitiveLoad).toBeNull();
  });

  it('does not invent a face state when the payload carries no face block', () => {
    const s = feed(initialLiveState(), telemetryMessage({ fps: 30 }));
    expect(s.telemetry.updatedAt).toBe(T0);
    expect(s.faceMatch.state).toBeNull();
    expect(s.faceMatch.pid).toBeNull();
  });
});

/* ------------------------------------------------------------------ threats */

describe('threat accounting', () => {
  it('reports the live flag and counts events separately', () => {
    let s = initialLiveState();
    s = feed(s, telemetryMessage({ julia_physics: { critical_threat_flag: true, ttc_seconds: 1.2 } }));
    expect(s.telemetry.activeThreat).toBe(true);
    expect(s.telemetry.threatEvents).toBe(1);

    s = feed(s, telemetryMessage({ fps: 30 }));
    expect(s.telemetry.activeThreat).toBe(false);
    expect(s.telemetry.threatEvents).toBe(1); // the session total does not decrease
  });

  it('logs the time to collision when physics reports one', () => {
    const s = feed(
      initialLiveState(),
      telemetryMessage({ julia_physics: { critical_threat_flag: true, ttc_seconds: 1.234 } }),
    );
    expect(s.logs.at(-1)?.type).toBe('critical');
    expect(s.logs.at(-1)?.text).toContain('1.23');
  });

  it('survives a physics packet with no usable ttc', () => {
    const s = feed(
      initialLiveState(),
      telemetryMessage({ julia_physics: { critical_threat_flag: true } }),
    );
    expect(s.logs.at(-1)?.text).toContain('?');
  });
});

/* --------------------------------------------------------------- overlay */

describe('detection overlay', () => {
  it('keeps only boxes it can actually place', () => {
    const boxes = readDetections([
      { label: 'person', x: 1, y: 2, width: 10, height: 20, depth_m: 3.4, hazard_level: 1 },
      { label: 'bad', x: 'NaN', y: 0, width: 10, height: 10 },
      { label: 'zero', x: 0, y: 0, width: 0, height: 10 },
      null,
      'not an object',
    ]);
    expect(boxes.map((b) => b.label)).toEqual(['person']);
    expect(boxes[0].depth_m).toBe(3.4);
  });

  it('reports an absent depth as unknown rather than zero', () => {
    const [box] = readDetections([{ label: 'x', x: 0, y: 0, width: 5, height: 5 }]);
    expect(box.depth_m).toBeNull();
  });

  it('ignores a detections field that is not a list', () => {
    expect(readDetections(undefined)).toEqual([]);
    expect(readDetections({})).toEqual([]);
  });
});

/* --------------------------------------------------------------- alerts */

describe('governance and ADL alerts', () => {
  it('raises an assertive alert and remembers when the SOS started', () => {
    let s = reduce(initialLiveState(), { kind: 'message', raw: { type: 'governance_alert', action: 'SOS_DISPATCH' } }, T0);
    expect(s.sosSince).toBe(T0);
    expect(s.criticalAlert?.severity).toBe('critical');

    // A second dispatch must not reset the elapsed timer.
    s = reduce(s, { kind: 'message', raw: { type: 'governance_alert', action: 'SOS_DISPATCH' } }, T0 + 5000);
    expect(s.sosSince).toBe(T0);
  });

  it('treats a throttle as a caution, not a critical', () => {
    const s = feed(initialLiveState(), { type: 'governance_alert', action: 'THROTTLE' });
    expect(s.criticalAlert?.severity).toBe('warning');
    expect(s.sosSince).toBeNull();
  });

  it('carries an ADL alert message through verbatim', () => {
    const s = feed(initialLiveState(), {
      type: 'adl_alert',
      severity: 'critical',
      message: 'Stove left on for 22 minutes.',
    });
    expect(s.criticalAlert?.message).toBe('Stove left on for 22 minutes.');
    expect(s.logs.at(-1)?.type).toBe('critical');
  });

  it('reports a pipeline fault without clobbering the last known vitals', () => {
    let s = feed(initialLiveState(), telemetryMessage({ fps: 30, battery: 80 }));
    s = feed(s, telemetryMessage({ pipeline_fault: true, detail: 'TypeError: boom' }));
    expect(s.logs.at(-1)?.text).toContain('TypeError: boom');
    expect(s.telemetry.fps).toBe(30);
  });
});

/* ------------------------------------------------------------------- logs */

describe('the reasoning trail', () => {
  it('is bounded', () => {
    let logs = initialLiveState().logs;
    for (let i = 0; i < LOG_CAP + 25; i++) logs = appendLog(logs, 'info', `row ${i}`);
    expect(logs.length).toBe(LOG_CAP);
    expect(logs.at(-1)?.text).toBe(`row ${LOG_CAP + 24}`);
  });
});

/* ----------------------------------------------------------------- client */

function fakeSocket(): TelemetrySocket & { emit: (m: unknown) => void; closed: boolean } {
  const s = {
    onopen: null,
    onclose: null,
    onerror: null,
    onmessage: null,
    closed: false,
    close() {
      this.closed = true;
    },
    emit(m: unknown) {
      this.onmessage?.({ data: JSON.stringify(m) });
    },
  } as TelemetrySocket & { emit: (m: unknown) => void; closed: boolean };
  return s;
}

describe('the socket lifecycle', () => {
  it('reports live on open and delivers parsed messages', () => {
    const events: TelemetryEvent[] = [];
    const socket = fakeSocket();
    startTelemetryClient({
      createSocket: () => socket,
      onEvent: (e) => events.push(e),
      onRejected: () => {},
    });

    socket.onopen?.({});
    socket.emit(telemetryMessage({ fps: 30 }));

    expect(events.some((e) => e.kind === 'link' && e.link === 'live')).toBe(true);
    expect(events.some((e) => e.kind === 'message')).toBe(true);
  });

  it('returns to the gate on 1008 and does not retry', () => {
    // BUG-37: main.py closes the socket with WS_1008_POLICY_VIOLATION when the token
    // is wrong. Retrying identically can never succeed.
    const events: TelemetryEvent[] = [];
    const onRejected = vi.fn();
    const setTimeoutFn = vi.fn();
    const socket = fakeSocket();

    startTelemetryClient({
      createSocket: () => socket,
      onEvent: (e) => events.push(e),
      onRejected,
      setTimeoutFn: setTimeoutFn as unknown as typeof setTimeout,
    });

    socket.onclose?.({ code: 1008 });

    expect(onRejected).toHaveBeenCalledOnce();
    expect(setTimeoutFn).not.toHaveBeenCalled();
    expect(events.at(-1)).toMatchObject({ kind: 'link', link: 'rejected' });
  });

  it('reconnects after any other close', () => {
    // BUG-40: a single backend restart used to leave the caregiver view permanently
    // dead with no visible indication.
    const events: TelemetryEvent[] = [];
    const setTimeoutFn = vi.fn();
    const socket = fakeSocket();

    startTelemetryClient({
      createSocket: () => socket,
      onEvent: (e) => events.push(e),
      onRejected: () => {},
      setTimeoutFn: setTimeoutFn as unknown as typeof setTimeout,
    });

    socket.onclose?.({ code: 1006 });

    expect(events.at(-1)).toMatchObject({ kind: 'link', link: 'retrying' });
    expect(setTimeoutFn).toHaveBeenCalledWith(expect.any(Function), RECONNECT_DELAY_MS);
  });

  it('stops cleanly and ignores a close that arrives afterwards', () => {
    const events: TelemetryEvent[] = [];
    const setTimeoutFn = vi.fn();
    const socket = fakeSocket();

    const client = startTelemetryClient({
      createSocket: () => socket,
      onEvent: (e) => events.push(e),
      onRejected: () => {},
      setTimeoutFn: setTimeoutFn as unknown as typeof setTimeout,
    });

    client.stop();
    const afterStop = events.length;
    socket.onclose?.({ code: 1006 });

    expect(socket.closed).toBe(true);
    expect(events.length).toBe(afterStop);
    expect(setTimeoutFn).not.toHaveBeenCalled();
  });

  it('survives a socket factory that throws', () => {
    const events: TelemetryEvent[] = [];
    const setTimeoutFn = vi.fn();
    startTelemetryClient({
      createSocket: () => {
        throw new Error('no network');
      },
      onEvent: (e) => events.push(e),
      onRejected: () => {},
      setTimeoutFn: setTimeoutFn as unknown as typeof setTimeout,
    });
    expect(events.at(-1)).toMatchObject({ kind: 'link', link: 'retrying' });
    expect(setTimeoutFn).toHaveBeenCalled();
  });

  it('does not throw on a malformed frame', () => {
    const socket = fakeSocket();
    const events: TelemetryEvent[] = [];
    startTelemetryClient({
      createSocket: () => socket,
      onEvent: (e) => events.push(e),
      onRejected: () => {},
    });
    const before = events.length;
    expect(() => socket.onmessage?.({ data: 'not json' })).not.toThrow();
    expect(events.length).toBe(before);
  });
});

/* -------------------------------------------------------------- utilities */

describe('numberOr', () => {
  it('keeps the previous value rather than inventing one', () => {
    expect(numberOr(undefined, 42)).toBe(42);
    expect(numberOr(null, 42)).toBe(42);
    expect(numberOr(Number.NaN, 42)).toBe(42);
    expect(numberOr('nope', 42)).toBe(42);
    expect(numberOr(7, 42)).toBe(7);
    expect(numberOr(0, 42)).toBe(0);
  });
});

describe('Phase 4 clinical matrix telemetry upgrades', () => {
  it('normalizes string and nested motion_state payloads uniformly', () => {
    const s1 = feed(initialLiveState(), telemetryMessage({ motion_state: 'walking' }));
    expect(s1.telemetry.motionState).toBe('walking');
    const s2 = feed(s1, telemetryMessage({ motion_state: { state: 'stopping' } }));
    expect(s2.telemetry.motionState).toBe('stopping');
  });

  it('escalates pipeline faults to assertive critical alert without wiping prior vitals', () => {
    let s = feed(initialLiveState(), telemetryMessage({ fps: 28, battery: 91 }));
    s = feed(s, telemetryMessage({ pipeline_fault: true, detail: 'OOM' }));
    expect(s.telemetry.fps).toBe(28);
    expect(s.telemetry.pipelineFault).toBe('OOM');
    expect(s.criticalAlert?.severity).toBe('critical');
  });

  it('dispatches binary JPEG frame URLs instead of choking on JSON.parse', () => {
    const events: TelemetryEvent[] = [];
    const socket = fakeSocket();
    const createObj = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:frame-1');
    const revokeObj = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

    const client = startTelemetryClient({
      createSocket: () => socket,
      onEvent: (e) => events.push(e),
      onRejected: () => {},
    });

    const blob = new Blob([new Uint8Array([0xff, 0xd8])], { type: 'image/jpeg' });
    socket.onmessage?.({ data: blob });

    expect(events.some((e) => e.kind === 'frame' && e.url === 'blob:frame-1')).toBe(true);
    client.stop();
    expect(revokeObj).toHaveBeenCalledWith('blob:frame-1');
    createObj.mockRestore();
    revokeObj.mockRestore();
  });

  it('deduplicates repeated data.label logs and tracks batterySource', () => {
    let s = initialLiveState();
    s = feed(s, telemetryMessage({ label: 'chair', battery: 72, battery_source: 'phone' }));
    expect(s.telemetry.batterySource).toBe('phone');
    const countAfterFirst = s.logs.length;
    s = feed(s, telemetryMessage({ label: 'chair', battery: 71, battery_source: 'phone' }));
    expect(s.logs.length).toBe(countAfterFirst);
    s = feed(s, telemetryMessage({ label: 'person' }));
    expect(s.logs.length).toBeGreaterThan(countAfterFirst);
  });

  it('keeps pipelineFault across heartbeat packets and clears it on real frame telemetry', () => {
    let s = feed(initialLiveState(), telemetryMessage({ pipeline_fault: true, detail: 'Bad frame' }));
    expect(s.telemetry.pipelineFault).toBe('Bad frame');
    s = feed(s, telemetryMessage({ fps: 30 }));
    expect(s.telemetry.pipelineFault).toBe('Bad frame');
    s = feed(s, telemetryMessage({ fps: 30, detections: [] }));
    expect(s.telemetry.pipelineFault).toBeNull();
  });

  it('counts threatEvents only on rising edge and does not overwrite critical alert with warning', () => {
    let s = feed(initialLiveState(), { type: 'governance_alert', action: 'SOS_DISPATCH' });
    expect(s.criticalAlert?.severity).toBe('critical');
    s = feed(s, { type: 'governance_alert', action: 'THROTTLE' });
    expect(s.criticalAlert?.severity).toBe('critical');

    s = feed(s, telemetryMessage({ julia_physics: { critical_threat_flag: true, ttc_seconds: 1.5 } }));
    expect(s.telemetry.threatEvents).toBe(1);
    s = feed(s, telemetryMessage({ julia_physics: { critical_threat_flag: true, ttc_seconds: 1.2 } }));
    expect(s.telemetry.threatEvents).toBe(1);
    s = feed(s, telemetryMessage({ julia_physics: { critical_threat_flag: false } }));
    s = feed(s, telemetryMessage({ julia_physics: { critical_threat_flag: true, ttc_seconds: 1.0 } }));
    expect(s.telemetry.threatEvents).toBe(2);
  });
});
