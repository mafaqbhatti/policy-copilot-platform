import { NavLink, Outlet } from 'react-router-dom';
import { useApp } from '../context/AppContext';
import { PERSONAS, type PersonaKey } from '../lib/personas';
import { StateBanners } from './StateBanners';

const NAV_ITEMS = [
  { to: '/', label: 'Assistant', end: true },
  { to: '/approvals', label: 'Approvals & runs', end: false },
  { to: '/trust', label: 'Trust console', end: false },
  { to: '/metrics', label: 'Metrics & evals', end: false },
  { to: '/architecture', label: 'Architecture', end: false },
];

export function AppLayout() {
  const { config, serverStatus, session, signingIn, selectPersona, signOut } = useApp();

  return (
    <div className="app-shell">
      <a href="#main-content" className="skip-link">
        Skip to main content
      </a>

      <header className="topbar">
        <div className="topbar-inner">
          <NavLink to="/" className="brand">
            <span className="brand-mark" aria-hidden="true">
              PC
            </span>
            <span>Policy Copilot Platform</span>
          </NavLink>

          <nav className="nav-links" aria-label="Primary navigation">
            {NAV_ITEMS.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                className={({ isActive }) => `nav-link${isActive ? ' active' : ''}`}
              >
                {item.label}
              </NavLink>
            ))}
          </nav>

          <div className="topbar-controls">
            {session.signedIn && session.persona ? (
              <>
                <label htmlFor="persona-switcher" className="muted" style={{ fontSize: '0.8125rem' }}>
                  Persona
                </label>
                <select
                  id="persona-switcher"
                  className="persona-select"
                  value={session.persona.key}
                  disabled={signingIn}
                  onChange={(e) => void selectPersona(e.target.value as PersonaKey)}
                >
                  {PERSONAS.map((p) => (
                    <option key={p.key} value={p.key}>
                      {p.name} ({p.title})
                    </option>
                  ))}
                </select>
                <button type="button" className="btn btn-sm" onClick={() => void signOut()}>
                  Sign out
                </button>
              </>
            ) : (
              <span className="tag">Signed out</span>
            )}
            <span
              className={`tag ${
                serverStatus === 'ready'
                  ? 'tag-signal'
                  : serverStatus === 'unreachable'
                    ? 'tag-crimson'
                    : ''
              }`}
              aria-label={`Server status: ${serverStatus}`}
            >
              {serverStatus === 'ready'
                ? 'API ready'
                : serverStatus === 'waking'
                  ? 'Waking API'
                  : 'API offline'}
            </span>
          </div>
        </div>
      </header>

      <div className="notice-strip">
        <div className="notice-inner">
          <span>
            {config?.notice ??
              'Synthetic demo data only. Do not submit personal, confidential, or real company information.'}
          </span>
          {session.persona && (
            <span>
              Active roles: <code className="mono">{session.persona.roles.join(', ')}</code>
            </span>
          )}
        </div>
      </div>

      <main id="main-content" className="workspace">
        <StateBanners />
        <Outlet />
      </main>
    </div>
  );
}
