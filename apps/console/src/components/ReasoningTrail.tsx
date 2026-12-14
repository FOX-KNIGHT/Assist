import { useEffect, useRef } from 'react';
import { cx } from '../lib/cx';
import { fmtClock } from '../lib/format';
import type { LogEntry } from '../lib/types';
import { Icon } from './Icon';
import { Card } from './primitives';

interface ReasoningTrailProps {
  logs: LogEntry[];
}

/**
 * P1-5, and the single most important thing not to lose in a redesign.
 *
 * `aria-live="assertive"` on this list forces a screen reader to interrupt
 * whatever it is saying every time a routine info line lands. Genuine
 * emergencies are announced by the assertive region above the status spine.
 * This list stays "polite" — it queues behind whatever is already speaking.
 *
 * It is also deliberately not a green-on-black terminal. Normal readable text,
 * a dim timestamp column, and a 2px severity gutter.
 */
export function ReasoningTrail({ logs }: ReasoningTrailProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const pinnedRef = useRef(true);

  // Follow new entries, but stop following the moment the caregiver scrolls up
  // to read something — yanking the viewport away mid-read is worse than a
  // stale view they can see is stale.
  useEffect(() => {
    const el = scrollRef.current;
    if (el && pinnedRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [logs]);

  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    pinnedRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
  };

  return (
    <Card
      title="Reasoning trail"
      bodyClassName="card__body--flush"
      aside={<Icon name="history" size={16} />}
    >
      <div
        className="trail"
        ref={scrollRef}
        onScroll={onScroll}
        role="log"
        aria-live="polite"
        aria-atomic="false"
        tabIndex={0}
      >
        {logs.map((log) => (
          <div key={log.id} className={cx('trail__row', `trail__row--${log.type}`)}>
            <span className="trail__time">{fmtClock(log.at)}</span>
            <span className="trail__text">{log.text}</span>
          </div>
        ))}
        <p className="trail__idle">
          <span className="trail__time" aria-hidden="true">
            ···
          </span>
          Waiting for new events
        </p>
      </div>
    </Card>
  );
}
