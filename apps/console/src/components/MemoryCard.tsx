import { Icon } from './Icon';
import { Card, Readout } from './primitives';

interface MemoryCardProps {
  objective: string;
  consolidating: boolean;
  cleaning: boolean;
  onEndTrip: () => void;
  onCleanMemory: () => void;
}

/**
 * The two memory actions, plus the constants the RAG layer is configured with.
 *
 * Episodic logs and the cull threshold are configuration this dashboard is not
 * told at runtime — there is no endpoint that reports either — so they are
 * labelled as configuration rather than dressed up as live readouts.
 */
export function MemoryCard({
  objective,
  consolidating,
  cleaning,
  onEndTrip,
  onCleanMemory,
}: MemoryCardProps) {
  return (
    <Card title="Memory &amp; routing">
      <div className="readout">
        <span className="label">Current objective</span>
        <span className="data-md readout__value" style={{ color: 'var(--accent)' }}>
          {objective}
        </span>
      </div>

      <div className="stack">
        <button
          type="button"
          className="btn btn--primary btn--block"
          onClick={onEndTrip}
          disabled={consolidating}
          aria-busy={consolidating}
        >
          <Icon name="square" size={15} />
          {consolidating ? 'Consolidating…' : 'End trip and consolidate'}
        </button>
        <button
          type="button"
          className="btn btn--ghost btn--block"
          onClick={onCleanMemory}
          disabled={cleaning}
          aria-busy={cleaning}
        >
          <Icon name="eraser" size={15} />
          {cleaning ? 'Cleaning…' : 'Clean memory'}
        </button>
      </div>

      <div className="rule" />

      <div className="readouts">
        <Readout label="Episodic logs" value="—" tone="dim" />
        <Readout label="Cull threshold" value="7 days" tone="dim" />
        <p className="empty readout--wide">
          No runtime log count endpoint exposed yet; 7-day retention limit active.
        </p>
      </div>
    </Card>
  );
}
