import { useApp } from '../context/AppContext';

export function StateBanners() {
  const { config, serverStatus, wakeElapsedS, wakeAttempts, retryWake, quotaError, setQuotaError } = useApp();

  const progress = Math.min(1, wakeElapsedS / 60);

  return (
    <>
      {serverStatus === 'waking' && (
        <div className="banner banner-signal" role="status" aria-live="polite">
          <div className="banner-title">Waking API server</div>
          <p className="muted">
            The free-tier Render instance spins down after 15 minutes of inactivity and takes up to
            60 seconds to start. Elapsed: {wakeElapsedS}s (attempt {wakeAttempts}), retrying automatically.
          </p>
          <div className="wake-progress" aria-hidden="true">
            <div
              className="wake-progress-bar"
              style={{ transform: `scaleX(${Math.max(0.08, progress)})` }}
            />
          </div>
        </div>
      )}

      {serverStatus === 'unreachable' && (
        <div className="banner banner-crimson" role="alert">
          <div className="banner-title">API server unreachable</div>
          <p>
            Could not reach the backend after {wakeElapsedS}s. Verify the Render service or local
            FastAPI server is running, then retry.
          </p>
          <div style={{ marginTop: '8px' }}>
            <button type="button" className="btn btn-sm" onClick={retryWake}>
              Retry connection
            </button>
          </div>
        </div>
      )}

      {config?.demo_paused && (
        <div className="banner banner-crimson" role="alert">
          <div className="banner-title">Demo temporarily paused</div>
          <p>
            Interactive chat, agent runs, and approvals are paused for maintenance
            (AIPLATFORM_DEMO_PAUSED=true). Public metrics, eval reports, and the architecture ledger
            remain readable.
          </p>
        </div>
      )}

      {quotaError && (
        <div className="banner banner-crimson" role="alert">
          <div className="row" style={{ justifyContent: 'space-between' }}>
            <div className="banner-title">Quota or rate limit reached</div>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setQuotaError(null)}
            >
              Dismiss
            </button>
          </div>
          <p>
            {quotaError.message}
            {quotaError.retryAfter ? ` Retry after ${quotaError.retryAfter}s.` : ''}
          </p>
        </div>
      )}
    </>
  );
}
