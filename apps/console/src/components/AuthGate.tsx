import { useState } from 'react';
import { API_BASE } from '../lib/api';
import { Icon } from './Icon';

interface AuthGateProps {
  error: string | null;
  onSubmit: (key: string) => void;
}

/**
 * BUG-38 fix, preserved: the original gate was a single button that flipped a
 * state variable which was never declared, without ever obtaining a credential.
 * It did not compile, and had it compiled it would have dropped the caregiver
 * into a dashboard whose every request was rejected with 403.
 */
export function AuthGate({ error, onSubmit }: AuthGateProps) {
  const [value, setValue] = useState('');

  return (
    <main className="gate">
      <form
        className="gate__card"
        onSubmit={(e) => {
          e.preventDefault();
          const key = value.trim();
          if (!key) return;
          setValue('');
          onSubmit(key);
        }}
      >
        <div>
          <p className="label">Blind Assistant</p>
          <h1 className="gate__title">Caregiver access</h1>
        </div>

        <p className="gate__note">
          Enter the operator key configured as <code>DASHBOARD_API_KEY</code> on
          the device. It is held for this browser tab only and is never written
          to durable storage.
        </p>

        <div className="field">
          <label className="label" htmlFor="api-key">
            Dashboard API key
          </label>
          <input
            className="input"
            id="api-key"
            type="password"
            autoComplete="off"
            autoFocus
            value={value}
            onChange={(e) => setValue(e.target.value)}
            placeholder="DASHBOARD_API_KEY"
            aria-describedby={error ? 'gate-error' : 'gate-endpoint'}
          />
          <p className="gate__note" id="gate-endpoint">
            Connecting to <code>{API_BASE}</code>
          </p>
        </div>

        {error ? (
          <p className="error-text" id="gate-error" role="alert">
            <Icon name="alert-triangle" size={15} />
            <span>{error}</span>
          </p>
        ) : null}

        <button
          type="submit"
          className="btn btn--primary btn--tall btn--block"
          disabled={!value.trim()}
        >
          Connect
        </button>
      </form>
    </main>
  );
}
