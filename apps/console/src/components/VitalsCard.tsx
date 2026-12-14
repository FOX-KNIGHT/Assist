import { fmtFixed, fmtInt, NO_VALUE } from '../lib/format';
import type { LinkState, Telemetry } from '../lib/types';
import { Card, Chip, Meter, Readout } from './primitives';

interface VitalsCardProps {
  telemetry: Telemetry;
  link: LinkState;
}

/**
 * Always-real numbers, and it says so with a LIVE chip.
 *
 * Nothing here is seeded. The previous build initialised this panel to
 * `fps: 120, latency: 12, battery: 87` and rendered those constants before a
 * single telemetry frame had arrived — a caregiver could read a full set of
 * healthy vitals off a device that was not running.
 */
export function VitalsCard({ telemetry, link }: VitalsCardProps) {
  const live = link === 'live' && telemetry.updatedAt !== null;
  const load = telemetry.cognitiveLoad;
  const deferring = load !== null && load >= 0.75;

  return (
    <Card
      title="System vitals"
      live="polite"
      aside={
        live ? (
          <Chip tone="live" dot>
            Live
          </Chip>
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
          label="Battery (TPU)"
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
