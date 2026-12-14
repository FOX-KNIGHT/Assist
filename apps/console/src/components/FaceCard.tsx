import { fmtFixed } from '../lib/format';
import type { FaceMatch } from '../lib/types';
import { Icon } from './Icon';
import { Card, Chip } from './primitives';

interface FaceCardProps {
  match: FaceMatch;
  approving: boolean;
  onApprove: (pid: string) => void;
  onDismiss: () => void;
}

/**
 * Advisory only. A face match can never influence navigation or a halt action.
 *
 * "Seen before" exists to close the elder-impersonation vector in
 * INTEGRATION.md §4: a passively-enrolled person is created with
 * `approved=False`, and until a caregiver approves them the assistant will only
 * say "you have met this person before" — never a name.
 */
export function FaceCard({
  match,
  approving,
  onApprove,
  onDismiss,
}: FaceCardProps) {
  return (
    <Card
      title="Face recognition"
      live="polite"
      aside={<Chip tone="idle">Advisory</Chip>}
    >
      {match.state === 'known' ? (
        <div className="person">
          <span className="person__avatar">
            <Icon name="user" size={16} />
          </span>
          <div className="person__body">
            <span className="person__name">
              <span>{match.name ?? 'Known person'}</span>
              {match.score !== null ? (
                <span className="person__score">
                  {fmtFixed(match.score * 100, 1)}%
                </span>
              ) : null}
            </span>
            {match.intro_text ? (
              <span className="person__note">{match.intro_text}</span>
            ) : null}
          </div>
        </div>
      ) : null}

      {match.state === 'seen' ? (
        <div className="person person--pending">
          <div className="person__row">
            <span className="person__avatar person__avatar--warn">
              <Icon name="user-search" size={16} />
            </span>
            <div className="person__body">
              <span className="person__name">
                <span>Seen before</span>
              </span>
              <span className="person__note">
                The assistant will not speak this person&apos;s name until you
                approve them.
              </span>
            </div>
          </div>
          {/* Approval is only offered when telemetry actually carried a gallery
              id. main.py's current payload does not, and a permanently dead
              Approve button would claim a control this build does not have. */}
          {match.pid ? (
            <div className="person__actions">
              <button
                type="button"
                className="btn btn--sm btn--primary"
                disabled={approving}
                aria-busy={approving}
                onClick={() => onApprove(match.pid as string)}
              >
                {approving ? 'Approving…' : 'Approve'}
              </button>
              <button
                type="button"
                className="btn btn--sm btn--ghost"
                disabled={approving}
                onClick={onDismiss}
              >
                Not now
              </button>
            </div>
          ) : (
            <p className="person__note">
              Approve them from the device: this build&apos;s telemetry does not
              carry the gallery id the <code>/api/face/approve</code> route
              needs.
            </p>
          )}
        </div>
      ) : null}

      {match.state === 'unknown' ? (
        <div className="person">
          <span className="person__avatar person__avatar--idle">
            <Icon name="user-search" size={16} />
          </span>
          <div className="person__body">
            <span className="person__name">
              <span>Unknown face</span>
            </span>
            <span className="person__note">
              No gallery match. The assistant stays silent about this person.
            </span>
          </div>
        </div>
      ) : null}

      {match.state === null ? (
        <div className="person">
          <span className="person__avatar person__avatar--idle">
            <Icon name="user" size={16} />
          </span>
          <div className="person__body">
            <span className="person__name">
              <span>No face reported</span>
            </span>
            <span className="person__note">
              This subsystem runs only when <code>FACE_REC_ENABLED=1</code> is
              set on the device.
            </span>
          </div>
        </div>
      ) : null}
    </Card>
  );
}
