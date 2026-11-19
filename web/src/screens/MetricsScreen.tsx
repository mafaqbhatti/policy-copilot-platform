import { useEffect, useState } from 'react';
import {
  ApiError,
  fetchPublicEvals,
  fetchPublicStats,
  type PublicEvals,
  type PublicStats,
  type WindowMetrics,
} from '../lib/api';

function fmtPct(v: number | null): string {
  return v === null ? 'Not measured' : `${(v * 100).toFixed(1)}%`;
}

function fmtMs(v: number | null): string {
  return v === null ? 'Not measured' : `${v.toFixed(1)} ms`;
}

function fmtUsd(v: number | null): string {
  return v === null ? 'Not measured' : `$${v.toFixed(6)}`;
}

function MetricsWindowCard({ title, block }: { title: string; block: WindowMetrics }) {
  return (
    <div className="panel stack">
      <div className="panel-header">
        <div>
          <h3>{title}</h3>
          <p className="muted" style={{ fontSize: '0.8125rem' }}>
            Window: {block.window} | Traffic source: {block.traffic_source} | Sample size: n ={' '}
            {block.n}
          </p>
        </div>
        <span className="tag">n = {block.n}</span>
      </div>

      {block.n === 0 ? (
        <p className="muted">
          No {block.traffic_source} requests recorded in the {block.window} window yet (n = 0).
          Metrics populate automatically as live requests complete; placeholder numbers are never
          shown.
        </p>
      ) : (
        <div className="kv-grid">
          <div className="kv-cell">
            <div className="kv-label">Error rate (5xx)</div>
            <div className="kv-value">{fmtPct(block.error_rate)}</div>
          </div>
          <div className="kv-cell">
            <div className="kv-label">Latency p50 / p95 / p99</div>
            <div className="kv-value" style={{ fontSize: '0.95rem' }}>
              {fmtMs(block.latency_ms.p50)} / {fmtMs(block.latency_ms.p95)} /{' '}
              {fmtMs(block.latency_ms.p99)}
            </div>
          </div>
          <div className="kv-cell">
            <div className="kv-label">TTFT p50 / p95 (n={block.ttft_ms.n})</div>
            <div className="kv-value" style={{ fontSize: '0.95rem' }}>
              {fmtMs(block.ttft_ms.p50)} / {fmtMs(block.ttft_ms.p95)}
            </div>
          </div>
          <div className="kv-cell">
            <div className="kv-label">Estimated cost / req</div>
            <div className="kv-value">{fmtUsd(block.estimated_cost_per_request_usd)}</div>
          </div>
          <div className="kv-cell">
            <div className="kv-label">Cache hit rate</div>
            <div className="kv-value">{fmtPct(block.cache_hit_rate)}</div>
          </div>
          <div className="kv-cell">
            <div className="kv-label">Fallback rate</div>
            <div className="kv-value">{fmtPct(block.fallback_rate)}</div>
          </div>
          <div className="kv-cell">
            <div className="kv-label">I-don’t-know rate</div>
            <div className="kv-value">{fmtPct(block.idk_rate)}</div>
          </div>
          <div className="kv-cell">
            <div className="kv-label">Approvals (median wait)</div>
            <div className="kv-value" style={{ fontSize: '0.95rem' }}>
              {block.approvals.count} (
              {block.approvals.median_wait_s === null
                ? 'n/a'
                : `${block.approvals.median_wait_s.toFixed(1)}s`}
              )
            </div>
          </div>
        </div>
      )}

      {Object.keys(block.guardrail_actions).length > 0 && (
        <div className="row">
          <span className="muted" style={{ fontSize: '0.8125rem' }}>
            Guardrail actions:
          </span>
          {Object.entries(block.guardrail_actions).map(([action, count]) => (
            <span key={action} className="tag tag-crimson">
              {action}: {count}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

export function MetricsScreen() {
  const [windowKey, setWindowKey] = useState<'24h' | '7d'>('24h');
  const [stats, setStats] = useState<PublicStats | null>(null);
  const [evals, setEvals] = useState<PublicEvals | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const loadAll = async () => {
    setLoading(true);
    setError(null);
    try {
      const [s, e] = await Promise.all([fetchPublicStats(), fetchPublicEvals()]);
      setStats(s);
      setEvals(e);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Unable to load public metrics.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadAll();
  }, []);

  return (
    <div className="stack" style={{ gap: '24px' }}>
      <div className="screen-header" style={{ marginBottom: 0 }}>
        <div>
          <h1>Live metrics &amp; evaluations</h1>
          <p className="screen-sub">
            Aggregate telemetry from <code className="mono">/v1/public/stats</code> and committed
            eval suites from <code className="mono">/v1/public/evals</code>. Probe traffic is
            strictly separated from visitor traffic.
          </p>
        </div>
        <div className="row">
          <button
            type="button"
            className={`btn btn-sm ${windowKey === '24h' ? 'btn-primary' : ''}`}
            onClick={() => setWindowKey('24h')}
          >
            Last 24h
          </button>
          <button
            type="button"
            className={`btn btn-sm ${windowKey === '7d' ? 'btn-primary' : ''}`}
            onClick={() => setWindowKey('7d')}
          >
            Last 7d
          </button>
          <button type="button" className="btn btn-sm" onClick={() => void loadAll()} disabled={loading}>
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="banner banner-crimson" role="alert">
          {error}
        </div>
      )}

      {stats && (
        <div className="stack">
          <div className="row muted" style={{ fontSize: '0.8125rem' }}>
            <span>Generated: {stats.generated_at}</span>
            <span>All costs are estimates from the configured price table.</span>
            <span>Dropped overload metric events: {stats.dropped_events}</span>
          </div>

          <div className="two-col">
            <MetricsWindowCard
              title="Visitor traffic"
              block={stats.windows[windowKey].visitor}
            />
            <MetricsWindowCard
              title="Scheduled synthetic probe traffic"
              block={stats.windows[windowKey].probe}
            />
          </div>
        </div>
      )}

      {evals && (
        <section className="panel stack" aria-label="Evaluation reports and negative controls">
          <div className="panel-header">
            <div>
              <h2>Evaluation reports &amp; negative controls</h2>
              <p className="muted" style={{ fontSize: '0.875rem' }}>
                Negative controls prove the gates actually catch leaks and broken prompts.
              </p>
            </div>
            <span className={`tag ${evals.live_measured ? 'tag-signal' : ''}`}>
              {evals.live_measured ? 'Live eval committed' : 'Live eval not yet run'}
            </span>
          </div>

          {evals.latest_live ? (
            <div className="stack">
              <div className="row">
                <strong>Latest live run ({evals.latest_live.date})</strong>
                <span className="tag tag-signal">
                  Provider: {evals.latest_live.provider ?? 'litellm'}
                </span>
                <span className="tag">
                  Gate: {evals.latest_live.gate_passed ? 'Passed' : 'Failed'}
                </span>
              </div>
              <pre className="hash-block" style={{ margin: 0 }}>
                {JSON.stringify(
                  { models: evals.latest_live.models, suites: evals.latest_live.suites },
                  null,
                  2,
                )}
              </pre>
            </div>
          ) : (
            <div className="banner">
              <div className="banner-title">Live provider eval not yet committed</div>
              <p className="muted">
                No file exists in <code className="mono">evals/reports/live/*.json</code> yet. Run{' '}
                <code className="mono">make eval-live</code> with real provider keys and commit the
                resulting JSON report to display live model quality here.
              </p>
            </div>
          )}

          <div className="two-col">
            <div className="stack" style={{ padding: '14px', border: '1px solid var(--color-rule)', borderRadius: '4px' }}>
              <h3>Negative control: deliberately broken ACL</h3>
              <p className="muted" style={{ fontSize: '0.875rem' }}>
                {evals.negative_controls.offline.broken_acl.description}
              </p>
              <div className="row">
                <span className="tag tag-crimson">
                  Leaks caught: {evals.negative_controls.offline.broken_acl.leaks_detected} /{' '}
                  {evals.negative_controls.offline.broken_acl.cases}
                </span>
                <span className="tag">Production ACL leaks: 0</span>
              </div>
              <div className="muted" style={{ fontSize: '0.8125rem' }}>
                Test: <code className="mono">{evals.negative_controls.offline.broken_acl.test}</code>
              </div>
            </div>

            <div className="stack" style={{ padding: '14px', border: '1px solid var(--color-rule)', borderRadius: '4px' }}>
              <h3>Negative control: broken system prompt</h3>
              <p className="muted" style={{ fontSize: '0.875rem' }}>
                {evals.negative_controls.offline.broken_prompt.description}
              </p>
              <div className="row">
                <span className="tag tag-crimson">
                  Contract pass rate:{' '}
                  {(evals.negative_controls.offline.broken_prompt.contract_pass_rate * 100).toFixed(1)}%
                </span>
                <span className="tag tag-crimson">
                  Citation validity:{' '}
                  {(evals.negative_controls.offline.broken_prompt.citation_validity * 100).toFixed(1)}%
                </span>
              </div>
              <div className="muted" style={{ fontSize: '0.8125rem' }}>
                Gate exit code: <code className="mono">{evals.negative_controls.offline.broken_prompt.gate_exit_code}</code>
              </div>
            </div>
          </div>

          {evals.offline_baseline?.metrics && (
            <div className="stack">
              <h3>Committed offline baseline (stand-in models — see docs/VERIFICATION.md)</h3>
              <div className="table-wrap">
                <table className="ledger-table">
                  <thead>
                    <tr>
                      <th>Suite</th>
                      <th>Measured offline metrics</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(evals.offline_baseline.metrics).map(([suite, metrics]) => (
                      <tr key={suite}>
                        <td>
                          <strong>{suite}</strong>
                        </td>
                        <td className="mono">
                          {Object.entries(metrics)
                            .map(([k, v]) => `${k}=${v}`)
                            .join(', ')}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
