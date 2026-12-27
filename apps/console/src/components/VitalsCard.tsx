import { fmtFixed, fmtInt, NO_VALUE } from '../lib/format';
import { STALE_AFTER_MS } from '../lib/status';
import type { LinkState, Telemetry } from '../lib/types';
import { Card, Chip, Meter, Readout } from './primitives';

interface VitalsCardProps {
  telemetry: Telemetry;
  link: LinkState;
  nowMs?: number;
}

export function VitalsCard({ telemetry, link, nowMs }: VitalsCardProps) {
  const now = nowMs ?? Date.now();
  const stale =
    telemetry.updatedAt !== null && now - telemetry.updatedAt > STALE_AFTER_MS;
  const live = link === 'live' && telemetry.updatedAt !== null && !stale;
  const load = telemetry.cognitiveLoad;
  const deferring = load !== null && load >= 0.75;
  const batteryLabel =
    telemetry.batterySource === 'phone'
      ? 'Battery (phone)'
      : telemetry.batterySource === 'laptop'
        ? 'Battery (laptop)'
        : 'Battery';

  return (
    <Card
      title="System vitals"
      live="polite"
      aside={
        live ? (
          <Chip tone="live" dot>
            Live
          </Chip>
        ) : stale ? (
          <Chip tone="demo">Stale</Chip>
        ) : (
          <Chip tone="idle">No data</Chip>
        )
      }
    >
      <div className="readouts">
        <Readout
          label="Camera FPS"
          value={fmtInt(telemetry.fps)}
          srValue={
            telemetry.fps === null
              ? 'Camera frame rate unknown'
              : `Camera frame rate ${fmtInt(telemetry.fps)} per second`
          }
        />
        <Readout
          label="IPC latency"
          value={
            telemetry.latency === null ? NO_VALUE : `${fmtInt(telemetry.latency)} ms`
          }
          srValue={
            telemetry.latency === null
              ? 'Inter-process latency unknown'
              : `Inter-process latency ${fmtInt(telemetry.latency)} milliseconds`
          }
        />
        <Readout
          label={batteryLabel}
          value={
            telemetry.battery === null
              ? NO_VALUE
              : `${fmtFixed(telemetry.battery, 1)}%`
          }
          tone={
            telemetry.battery !== null && telemetry.battery <= 20
              ? 'warn'
              : 'default'
          }
          wide
          srValue={
            telemetry.battery === null
              ? 'Battery level not reported'
              : `Battery ${fmtFixed(telemetry.battery, 1)} percent`
          }
        />
      </div>

      <div className="rule" />

      {/* Feature 115: a 0..1 scene-demand score. Above ~0.75 the orchestrator
          raises the urgency floor and defers routine speech, so a caregiver
          watching a quiet dashboard needs to know the assistant is holding
          back deliberately rather than failing. */}
      <Meter
        label="Cognitive load"
        value={load}
        tone={load === null ? 'dim' : deferring ? 'warn' : 'ok'}
        caption={
          load === null
            ? 'Not measured yet.'
            : deferring
              ? 'Routine guidance deferred — critical alerts still speak.'
              : 'All guidance speaking.'
        }
      />
    </Card>
  );
}
