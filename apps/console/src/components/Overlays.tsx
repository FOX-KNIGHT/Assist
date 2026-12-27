import { useEffect, useRef, useState } from 'react';
import { useEscapeKey, useFocusTrap } from '../hooks/useDialogA11y';
import { fmtElapsed } from '../lib/format';
import type { DebriefData } from '../lib/types';
import { DebriefLists } from './DebriefLists';
import { Icon } from './Icon';

/* -------------------------------------------------------------------------
   Trip debrief
   ------------------------------------------------------------------------- */

interface DebriefDialogProps {
  data: DebriefData;
  onClose: () => void;
}

export function DebriefDialog({ data, onClose }: DebriefDialogProps) {
  const containerRef = useFocusTrap<HTMLDivElement>(true);
  const closeRef = useFocusOnMount<HTMLButtonElement>();
  useEscapeKey(onClose);

  return (
    <div className="scrim">
      <div
        className="dialog"
        ref={containerRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="debrief-title"
      >
        <header className="dialog__head">
          <h2 className="dialog__title" id="debrief-title">
            Trip debrief
          </h2>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={onClose}
            ref={closeRef}
          >
            <Icon name="x" size={14} />
            Close
          </button>
        </header>

        <div className="dialog__body">
          <p className="prose">{data.debrief}</p>
          <DebriefLists debrief={data} />
        </div>

        <footer className="dialog__foot">
          <button type="button" className="btn btn--primary" onClick={onClose}>
            Done
          </button>
        </footer>
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------
   SOS takeover

   Raised by a `governance_alert` with `action: "SOS_DISPATCH"` — the Rust
   guardian dispatching on its own, independently of this dashboard. The
   message carries no contact details, so this screen does not claim any: it
   says what actually happened and offers the one channel that exists.
   ------------------------------------------------------------------------- */

interface SosTakeoverProps {
  since: number;
  safeHavenPending: boolean;
  actionStatus: string | null;
  smsStatus: string | null;
  onRouteSafeHaven: () => void;
  onDismiss: () => void;
}

export function SosTakeover({
  since,
  safeHavenPending,
  actionStatus,
  smsStatus,
  onRouteSafeHaven,
  onDismiss,
}: SosTakeoverProps) {
  const elapsed = useElapsed(since);
  const containerRef = useFocusTrap<HTMLDivElement>(true);
  const dismissRef = useFocusOnMount<HTMLButtonElement>();
  useEscapeKey(onDismiss);

  return (
    <div
      className="sos"
      ref={containerRef}
      role="alertdialog"
      aria-modal="true"
      aria-labelledby="sos-title"
      aria-describedby="sos-desc"
    >
      <Icon name="shield-alert" size={40} />
      <h2 className="sos__title" id="sos-title">
        SOS dispatched
      </h2>
      <p className="sos__lede" id="sos-desc">
        The governance watchdog dispatched this on its own, because AI
        confidence fell below its safety threshold. Whether an SMS actually left
        the device depends on whether Twilio is configured.
      </p>
      <p className="sos__timer" aria-label={`Elapsed since dispatch: ${elapsed}`}>
        {elapsed}
      </p>
      <div className="sos__actions">
        <button
          type="button"
          className="btn btn--tall btn--primary"
          onClick={onRouteSafeHaven}
          disabled={safeHavenPending}
          aria-busy={safeHavenPending}
        >
          <Icon name="route" size={17} />
          {safeHavenPending ? 'Routing…' : 'Route to safe haven'}
        </button>
        <button
          type="button"
          className="btn btn--tall btn--ghost"
          onClick={onDismiss}
          ref={dismissRef}
        >
          Dismiss on this screen
        </button>
      </div>
      {actionStatus ? (
        <p className="notice" role="status">
          <Icon name="check-circle" size={15} />
          <span>
            {actionStatus}
            {smsStatus && smsStatus !== 'Not required'
              ? ` · SMS: ${smsStatus}`
              : ''}
          </span>
        </p>
      ) : null}
      <p className="empty">
        Dismissing clears this banner only. It does not recall the dispatch.
      </p>
    </div>
  );
}

/* -------------------------------------------------------------------------
   Voice query

   Replaces `window.prompt`, which cannot be styled, cannot be labelled for a
   screen reader, and blocks the event loop while telemetry is arriving. Same
   endpoint, same simulated-voice framing.
   ------------------------------------------------------------------------- */

interface VoiceQueryDialogProps {
  pending: boolean;
  onSubmit: (query: string) => void;
  onClose: () => void;
}

export function VoiceQueryDialog({
  pending,
  onSubmit,
  onClose,
}: VoiceQueryDialogProps) {
  const [value, setValue] = useState('');
  const containerRef = useFocusTrap<HTMLFormElement>(true);
  const inputRef = useFocusOnMount<HTMLInputElement>();
  useEscapeKey(onClose);

  return (
    <div className="scrim">
      <form
        className="dialog"
        ref={containerRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="voice-title"
        onSubmit={(e) => {
          e.preventDefault();
          const q = value.trim();
          if (!q) return;
          onSubmit(q);
        }}
      >
        <header className="dialog__head">
          <h2 className="dialog__title" id="voice-title">
            Simulate a voice query
          </h2>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={onClose}
          >
            <Icon name="x" size={14} />
            Close
          </button>
        </header>

        <div className="dialog__body">
          <p className="gate__note">
            Stands in for the user speaking. The answer is generated on the
            device and spoken aloud there, so keep it to something you would be
            comfortable interrupting them with.
          </p>
          <div className="field">
            <label className="label" htmlFor="voice-query">
              Query
            </label>
            <input
              className="input"
              id="voice-query"
              ref={inputRef}
              value={value}
              onChange={(e) => setValue(e.target.value)}
              placeholder="Where am I?"
              disabled={pending}
            />
          </div>
        </div>

        <footer className="dialog__foot">
          <button
            type="button"
            className="btn btn--ghost"
            onClick={onClose}
            disabled={pending}
          >
            Cancel
          </button>
          <button
            type="submit"
            className="btn btn--primary"
            disabled={pending || !value.trim()}
            aria-busy={pending}
          >
            <Icon name="mic" size={15} />
            {pending ? 'Asking…' : 'Ask'}
          </button>
        </footer>
      </form>
    </div>
  );
}

/* ---------------------------------------------------------------------- */

function useElapsed(since: number): string {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);
  return fmtElapsed(now - since);
}

function useFocusOnMount<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  useEffect(() => {
    ref.current?.focus();
  }, []);
  return ref;
}
