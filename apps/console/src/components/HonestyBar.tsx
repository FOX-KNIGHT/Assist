import type { HonestyFeatures } from '../lib/types';
import { Icon } from './Icon';

interface HonestyBarProps {
  features: HonestyFeatures | null;
  expanded: boolean;
  onToggle: () => void;
}

/**
 * Persistent, above all telemetry, never dismissible.
 *
 * The old build made this a 0.8rem toggle chip in the header, which is exactly
 * backwards: it is the answer to a reviewer's hardest question and the product's
 * clearest ethical commitment. It reports only what `scan_features.py` can
 * actually prove — that a `Feature N:` comment exists in the source — and says
 * outright that a reference is not a verification.
 */
export function HonestyBar({ features, expanded, onToggle }: HonestyBarProps) {
  const referenced = features?.referenced ?? null;
  const total = features?.total_blueprint_features ?? null;

  const summary =
    referenced === null || total === null
      ? 'Honesty mode — the feature index has not loaded, so nothing on this screen should be read as verified.'
      : `Honesty mode — ${referenced} of ${total} blueprint features are referenced in source. A reference is a comment, not a working feature.`;

  return (
    <aside className="honesty">
      <button
        type="button"
        className="honesty__row"
        onClick={onToggle}
        aria-expanded={expanded}
        aria-controls="honesty-detail"
      >
        <Icon name="info" size={16} />
        <span className="honesty__text">{summary}</span>
        <Icon name="chevron-down" size={16} className="honesty__chevron" />
      </button>

      {expanded ? (
        <div className="honesty__detail" id="honesty-detail">
          <p>
            This count comes from <code>scan_features.py</code>, which greps the
            codebase for <code>Feature N:</code> comments and writes{' '}
            <code>features.json</code>. It proves a comment exists. It does not
            prove the feature runs, and no number on this screen should be read
            as a verification.
          </p>
          {features?.software_referenced !== undefined &&
          features?.hardware_referenced !== undefined ? (
            <p>
              {features.software_referenced} are software references and{' '}
              {features.hardware_referenced} are hardware bridges.
            </p>
          ) : null}
          {features?.missing?.length ? (
            <p>
              Not referenced at all: {features.missing.join(', ')} — all
              hardware-dependent.
            </p>
          ) : null}
          <p>
            Subsystems whose output is an approximation label themselves at
            runtime: <code>[CLASSICAL]</code>, <code>[OFFLINE …]</code>,{' '}
            <code>[OCR UNAVAILABLE]</code>, <code>[DEMO MODE]</code>. Panels on
            this screen carry the same distinction as a chip in their header —{' '}
            <strong>LIVE</strong> for the running pipeline,{' '}
            <strong>DEMO SEQUENCE</strong> for a scripted one.
          </p>
        </div>
      ) : null}
    </aside>
  );
}
