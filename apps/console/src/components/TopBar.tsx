import { cx } from '../lib/cx';
import { fmtInt } from '../lib/format';
import type { LinkState, Telemetry } from '../lib/types';
import { Icon } from './Icon';

interface TopBarProps {
  link: LinkState;
  telemetry: Telemetry;
  onVoiceQuery: () => void;
  onOpenCaregiver: () => void;
}

const LINK_COPY: Record<LinkState, string> = {
  connecting: 'Connecting',
  live: 'Live',
  retrying: 'Reconnecting',
  rejected: 'Rejected',
};

export function TopBar({
  link,
  telemetry,
  onVoiceQuery,
  onOpenCaregiver,
}: TopBarProps) {
  const modifier =
    link === 'live' ? 'ok' : link === 'rejected' ? 'down' : 'warn';
  const dotModifier =
    link === 'live' ? 'ok' : link === 'rejected' ? 'alarm' : 'warn';

  // The rate is only worth showing once a frame has actually been measured.
  const rate =
    link === 'live' && telemetry.fps !== null
      ? `${fmtInt(telemetry.fps)} fps`
      : null;

  return (
    <header className="topbar">
      <div className="topbar__left">
        <span className="wordmark">Blind Assistant</span>
        <p className={cx('linkpill', `linkpill--${modifier}`)}>
          <span className={cx('dot', `dot--${dotModifier}`)} aria-hidden="true" />
          <span>
            {LINK_COPY[link]}
            {rate ? ` · ${rate}` : ''}
          </span>
        </p>
      </div>

      <div className="topbar__right">
        <button type="button" className="btn btn--quiet" onClick={onVoiceQuery}>
          <Icon name="mic" size={15} />
          Simulate voice query
        </button>
        <button
          type="button"
          className="btn btn--primary"
          onClick={onOpenCaregiver}
        >
          <Icon name="shield" size={15} />
          Caregiver controls
        </button>
      </div>
    </header>
  );
}
