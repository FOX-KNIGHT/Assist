import { cx } from '../lib/cx';
import { fmtClock } from '../lib/format';
import type { CriticalAlert } from '../lib/types';
import type { SpineState } from '../lib/status';
import { Icon } from './Icon';

/* -------------------------------------------------------------------------
   Critical alert region.

   P1-5, restated so a redesign cannot quietly lose it: the reasoning trail is
   aria-live="polite" and only governance and ADL alerts are assertive. This
   element is the *only* assertive region on the page. Routine chatter must
   never interrupt a screen reader mid-sentence.
   ------------------------------------------------------------------------- */

interface CriticalAlertsProps {
  alert: CriticalAlert | null;
  onDismiss: () => void;
}

export function CriticalAlertRegion({ alert, onDismiss }: CriticalAlertsProps) {
  return (
    <div role="alert" aria-live="assertive" aria-atomic="true">
      {alert ? (
        <div
          className={cx(
            'critical',
            alert.severity === 'critical' ? 'critical--alarm' : 'critical--warn',
          )}
        >
          <Icon
            name={alert.severity === 'critical' ? 'alert-triangle' : 'shield-alert'}
            size={18}
          />
          <span className="critical__text">{alert.message}</span>
          <span className="critical__time">{fmtClock(alert.at)}</span>
          <button
            type="button"
            className="btn btn--sm btn--ghost"
            onClick={onDismiss}
          >
            Acknowledge
          </button>
        </div>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------------------
   Status spine — the loudest element on the page, and the one thing a
   caregiver should be able to read from three metres away.
   ------------------------------------------------------------------------- */

interface StatusSpineProps {
  state: SpineState;
  activeThreats: number;
  threatEvents: number;
  /** False while the link is down: an unknown count must not render as 0. */
  countKnown: boolean;
}

export function StatusSpine({
  state,
  activeThreats,
  threatEvents,
  countKnown,
}: StatusSpineProps) {
  return (
    <section
      className={cx('spine', `spine--${state.tone}`)}
      aria-label="System status"
      aria-live="polite"
    >
      <div className="spine__main">
        <Icon name={state.icon} size={28} className="spine__icon" />
        <div>
          <h1 className="spine__heading">{state.heading}</h1>
          <p className="spine__sub">{state.sub}</p>
        </div>
      </div>

      <div className="spine__readout">
        <span className="data-xl spine__count">
          {countKnown ? activeThreats : '—'}
        </span>
        <span className="label">Active threats</span>
        <span className="spine__events">
          {threatEvents} {threatEvents === 1 ? 'event' : 'events'} this session
        </span>
      </div>
    </section>
  );
}
