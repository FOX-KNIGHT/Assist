import type { ReactNode } from 'react';
import { cx } from '../lib/cx';
import { Icon, type IconName } from './Icon';

/* -------------------------------------------------------------------------
   Card — the single container vocabulary. 1px hairline, 10px radius, a header
   strip that can carry a provenance chip. Never nested.
   ------------------------------------------------------------------------- */

interface CardProps {
  title: string;
  /** Provenance, actions, or a trailing glyph. Sits right of the title. */
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
  labelledById?: string;
  /** Passed straight through to the <section>; used for aria-live regions. */
  live?: 'polite' | 'off';
}

export function Card({
  title,
  aside,
  children,
  className,
  bodyClassName,
  labelledById,
  live,
}: CardProps) {
  const headingId = labelledById ?? `card-${slug(title)}`;
  return (
    <section
      className={cx('card', className)}
      aria-labelledby={headingId}
      aria-live={live}
    >
      <div className="card__head">
        <h2 className="card__title" id={headingId}>
          {title}
        </h2>
        {aside}
      </div>
      <div className={cx('card__body', bodyClassName)}>{children}</div>
    </section>
  );
}

/* -------------------------------------------------------------------------
   Provenance chip — the honesty convention, made visual. A caregiver must
   never have to guess whether a panel is live or scripted.
   ------------------------------------------------------------------------- */

interface ChipProps {
  tone?: 'live' | 'demo' | 'idle' | 'neutral';
  icon?: IconName;
  dot?: boolean;
  children: ReactNode;
  title?: string;
}

export function Chip({ tone = 'neutral', icon, dot, children, title }: ChipProps) {
  return (
    <span
      className={cx('chip', tone !== 'neutral' && `chip--${tone}`)}
      title={title}
    >
      {dot ? (
        <span
          className={cx('dot', tone === 'live' && 'dot--ok')}
          aria-hidden="true"
        />
      ) : null}
      {icon ? <Icon name={icon} size={11} /> : null}
      {children}
    </span>
  );
}

/* -------------------------------------------------------------------------
   Readout — a monospaced tabular figure over a caps label. `—` when unknown.
   ------------------------------------------------------------------------- */

interface ReadoutProps {
  label: string;
  value: string;
  tone?: 'default' | 'dim' | 'ok' | 'warn' | 'alarm';
  wide?: boolean;
  /** Overrides what a screen reader announces, e.g. to expand a unit. */
  srValue?: string;
}

export function Readout({
  label,
  value,
  tone = 'default',
  wide,
  srValue,
}: ReadoutProps) {
  return (
    <div className={cx('readout', wide && 'readout--wide')}>
      <span className="label">{label}</span>
      <span
        className={cx(
          'data-md',
          'readout__value',
          tone !== 'default' && `readout__value--${tone}`,
        )}
      >
        {srValue ? (
          <>
            <span aria-hidden="true">{value}</span>
            <span className="visually-hidden">{srValue}</span>
          </>
        ) : (
          value
        )}
      </span>
    </div>
  );
}

/* -------------------------------------------------------------------------
   Meter — a ruled scale. The tick marks are a measuring instrument, not a
   texture, which is the only reason a repeating gradient belongs here.
   ------------------------------------------------------------------------- */

interface MeterProps {
  label: string;
  /** 0..1, or null when nothing has been measured yet. */
  value: number | null;
  caption: string;
  tone: 'ok' | 'warn' | 'dim';
}

export function Meter({ label, value, caption, tone }: MeterProps) {
  const fraction = value === null ? 0 : Math.min(1, Math.max(0, value));
  return (
    <div className="meter">
      <div className="meter__row">
        <span className="label">{label}</span>
        <span
          className={cx(
            'data-sm',
            tone === 'warn' && 'readout__value--warn',
            tone === 'ok' && 'readout__value--ok',
            tone === 'dim' && 'readout__value--dim',
          )}
        >
          {value === null ? '—' : value.toFixed(2)}
        </span>
      </div>
      <div
        className="meter__track"
        role="meter"
        aria-valuemin={0}
        aria-valuemax={1}
        aria-valuenow={value ?? undefined}
        aria-label={label}
      >
        <span className="meter__ticks" aria-hidden="true" />
        <span
          className={cx('meter__fill', tone !== 'ok' && `meter__fill--${tone}`)}
          style={{ transform: `scaleX(${fraction})` }}
        />
      </div>
      <p className="meter__caption">{caption}</p>
    </div>
  );
}

/* ---------------------------------------------------------------------- */

function slug(text: string): string {
  return text.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
}
