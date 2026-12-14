import { fmtFixed, NO_VALUE } from '../lib/format';
import { CAREGIVER_ACTIONS } from '../lib/caregiverActions';
import type { DebriefData, Telemetry } from '../lib/types';
import { DebriefLists } from './DebriefLists';
import { useEscapeKey, useFocusTrap } from '../hooks/useDialogA11y';
import { Icon } from './Icon';
import { Card } from './primitives';

interface CaregiverControlsProps {
  telemetry: Telemetry;
  assistancePaused: boolean;
  sosActive: boolean;
  pendingAction: string | null;
  actionStatus: string | null;
  smsStatus: string | null;
  debrief: DebriefData | null;
  onAction: (type: string) => void;
  onClose: () => void;
}

export function CaregiverControls({
  telemetry,
  assistancePaused,
  sosActive,
  pendingAction,
  actionStatus,
  smsStatus,
  debrief,
  onAction,
  onClose,
}: CaregiverControlsProps) {
  const containerRef = useFocusTrap<HTMLDivElement>(true);
  useEscapeKey(onClose);

  return (
    <div
      className="caregiver"
      ref={containerRef}
      role="dialog"
      aria-modal="true"
      aria-labelledby="caregiver-title"
    >
      <header className="caregiver__head">
        <div>
          <h2 className="dialog__title" id="caregiver-title">
            Caregiver controls
          </h2>
          <p className="gate__note">
            Every control here speaks to the user. Use them knowing they will be
            heard.
          </p>
        </div>
        <button type="button" className="btn btn--ghost" onClick={onClose}>
          <Icon name="x" size={15} />
          Close
        </button>
      </header>

      <div className="caregiver__body">
        <div className="col">
          <Card title="User state">
            <div>
              <div className="kv">
                <span className="label">Assistance</span>
                <span className="kv__v">
                  {assistancePaused ? 'Routine guidance paused' : 'Running'}
                </span>
              </div>
              <div className="kv">
                <span className="label">SOS</span>
                <span className="kv__v">
                  {sosActive ? 'Dispatched' : 'None'}
                </span>
              </div>
              <div className="kv">
                <span className="label">Battery</span>
                <span className="kv__v">
                  {telemetry.battery === null
                    ? NO_VALUE
                    : `${fmtFixed(telemetry.battery, 1)}%`}
                </span>
              </div>
              <div className="kv">
                <span className="label">Active threats</span>
                <span className="kv__v">
                  {telemetry.updatedAt === null
                    ? NO_VALUE
                    : telemetry.activeThreat
                      ? '1'
                      : '0'}
                </span>
              </div>
              <div className="kv">
                <span className="label">Posture / motion</span>
                <span className="kv__v">{telemetry.motionState ?? NO_VALUE}</span>
              </div>
              <div className="kv">
                <span className="label">Spatial targets</span>
                <span className="kv__v">
                  {telemetry.spatialObjects === null ? NO_VALUE : String(telemetry.spatialObjects)}
                </span>
              </div>
            </div>
          </Card>

          <Card title="Overrides">
            <div className="stack">
              {CAREGIVER_ACTIONS.map((action) => (
                <button
                  key={action.type}
                  type="button"
                  className={`btn btn--tall btn--block btn--${action.variant}`}
                  disabled={pendingAction !== null}
                  aria-busy={pendingAction === action.type}
                  onClick={() => onAction(action.type)}
                >
                  <Icon name={action.icon} size={17} />
                  {pendingAction === action.type ? 'Sending…' : action.label}
                </button>
              ))}
            </div>
            {actionStatus ? (
              <p className="notice">
                <Icon name="check-circle" size={15} />
                <span>
                  {actionStatus}
                  {smsStatus && smsStatus !== 'Not required'
                    ? ` · SMS: ${smsStatus}`
                    : ''}
                </span>
              </p>
            ) : null}
          </Card>
        </div>

        <Card title="Last trip debrief">
          {debrief ? (
            <>
              <p className="prose">{debrief.debrief}</p>
              <DebriefLists debrief={debrief} />
            </>
          ) : (
            <p className="empty">
              No debrief yet. Use “End trip and consolidate” on the dashboard to
              generate one from the episodic log.
            </p>
          )}
        </Card>
      </div>
    </div>
  );
}
