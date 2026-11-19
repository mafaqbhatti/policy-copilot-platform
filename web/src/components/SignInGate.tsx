import { useState } from 'react';
import { useApp } from '../context/AppContext';
import { getStoredDemoPassphrase } from '../lib/auth';
import { PERSONAS, type PersonaKey } from '../lib/personas';

export function SignInGate() {
  const { config, session, signingIn, selectPersona } = useApp();
  const [passphrase, setPassphrase] = useState(() => getStoredDemoPassphrase());
  const needsPassphrase = (config?.auth_mode ?? session.mode) === 'oidc' && !getStoredDemoPassphrase();

  const handlePick = async (key: PersonaKey) => {
    await selectPersona(key, passphrase || undefined);
  };

  return (
    <section className="panel signin-box" aria-labelledby="signin-heading">
      <div className="panel-header">
        <div>
          <h2 id="signin-heading">Sign in as a demo persona</h2>
          <p className="muted">
            Select a synthetic role to inspect cited answers, role-based redaction, approvals, and
            audit entries. Public sign-up is disabled.
          </p>
        </div>
        <span className="tag">{(config?.auth_mode ?? session.mode) === 'oidc' ? 'Supabase OIDC' : 'Local dev mode'}</span>
      </div>

      {needsPassphrase && (
        <div className="stack" style={{ marginBottom: '16px' }}>
          <label htmlFor="demo-passphrase" style={{ fontWeight: 500 }}>
            Demo sandbox passphrase
          </label>
          <input
            id="demo-passphrase"
            type="password"
            className="input"
            value={passphrase}
            onChange={(e) => setPassphrase(e.target.value)}
            placeholder="Enter the demo passphrase configured for this deployment"
            autoComplete="current-password"
          />
          <p className="muted" style={{ fontSize: '0.8125rem' }}>
            Stored only in browser sessionStorage so switching between personas stays one-click.
          </p>
        </div>
      )}

      {session.error && (
        <div className="banner banner-crimson" role="alert">
          {session.error}
        </div>
      )}

      <div className="persona-grid">
        {PERSONAS.map((persona) => (
          <button
            key={persona.key}
            type="button"
            className="persona-btn"
            disabled={signingIn}
            onClick={() => void handlePick(persona.key)}
          >
            <span style={{ fontWeight: 600 }}>{persona.name}</span>
            <span className="tag tag-signal">{persona.title}</span>
            <span className="muted" style={{ fontSize: '0.8125rem' }}>
              {persona.summary}
            </span>
          </button>
        ))}
      </div>
    </section>
  );
}
