import { useCallback, useEffect, useState } from 'react';
import { SignInGate } from '../components/SignInGate';
import { useApp } from '../context/AppContext';
import {
  ApiError,
  decideApproval,
  listApprovals,
  resetDemoTenant,
  startAgentRun,
  type AgentRunOut,
  type ApprovalItem,
} from '../lib/api';

const AGENT_PRESETS = [
  'Close ticket T-3 because the printer jam is fixed.',
  'List my open support tickets.',
  'Create a ticket: Monitor flickers on docking station.',
];

export function ApprovalsScreen() {
  const { config, session, setQuotaError } = useApp();
  const [prompt, setPrompt] = useState(AGENT_PRESETS[0]!);
  const [running, setRunning] = useState(false);
  const [lastRun, setLastRun] = useState<AgentRunOut | null>(null);
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [loadingApprovals, setLoadingApprovals] = useState(false);
  const [feedback, setFeedback] = useState<{ kind: 'info' | 'error'; text: string } | null>(null);
  const [reason, setReason] = useState('Verified issue resolution with requester.');

  const refreshApprovals = useCallback(async () => {
    if (!session.signedIn || !session.persona?.canApproveClose) {
      setApprovals([]);
      return;
    }
    setLoadingApprovals(true);
    try {
      const items = await listApprovals(session);
      setApprovals(items);
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : 'Unable to load pending approvals.';
      setFeedback({ kind: 'error', text: msg });
    } finally {
      setLoadingApprovals(false);
    }
  }, [session]);

  useEffect(() => {
    setLastRun(null);
    setFeedback(null);
    void refreshApprovals();
  }, [refreshApprovals, session.persona?.key, session.signedIn]);

  if (!session.signedIn || !session.persona) {
    return <SignInGate />;
  }

  const persona = session.persona;
  const paused = Boolean(config?.demo_paused);

  const handleStartRun = async (text: string) => {
    if (!text.trim() || paused) return;
    setRunning(true);
    setFeedback(null);
    try {
      const run = await startAgentRun(session, text.trim());
      setLastRun(run);
      if (run.state === 'awaiting_approval') {
        setFeedback({
          kind: 'info',
          text: `Run paused for human approval (${run.approval?.tool}). Switch to an IT Agent persona to approve, or test self-approval refusal below.`,
        });
      }
      await refreshApprovals();
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) {
        setQuotaError({ message: err.message, retryAfter: err.retryAfter });
      }
      setFeedback({
        kind: 'error',
        text: err instanceof ApiError ? err.message : 'Agent run failed.',
      });
    } finally {
      setRunning(false);
    }
  };

  const handleDecision = async (approval: ApprovalItem, decision: 'approve' | 'reject') => {
    setFeedback(null);
    try {
      const resumed = await decideApproval(
        session,
        approval.approval_id,
        decision,
        approval.args_hash,
        reason,
      );
      setLastRun(resumed);
      setFeedback({
        kind: 'info',
        text: `Decision "${decision}" recorded and run resumed -> state: ${resumed.state}.`,
      });
      await refreshApprovals();
    } catch (err) {
      setFeedback({
        kind: 'error',
        text:
          err instanceof ApiError
            ? `Refused (${err.status}): ${err.message}`
            : 'Approval decision failed.',
      });
    }
  };

  const handleReset = async () => {
    setFeedback(null);
    try {
      const res = await resetDemoTenant(session);
      setFeedback({
        kind: 'info',
        text: `Reset tenant ${res.tenant_id}: restored ${res.reset.tickets_created} baseline tickets.`,
      });
      setLastRun(null);
      await refreshApprovals();
    } catch (err) {
      setFeedback({
        kind: 'error',
        text: err instanceof ApiError ? err.message : 'Reset failed.',
      });
    }
  };

  return (
    <div>
      <div className="screen-header">
        <div>
          <h1>Approvals &amp; agent runs</h1>
          <p className="screen-sub">
            Destructive ticket actions pause at an approval gate bound to the SHA-256 hash of the
            exact arguments, with separation of duties enforced.
          </p>
        </div>
        <div className="row">
          {persona.canReadAudit && (
            <button type="button" className="btn btn-sm" onClick={() => void handleReset()}>
              Reset demo tickets
            </button>
          )}
        </div>
      </div>

      {feedback && (
        <div
          className={`banner ${feedback.kind === 'error' ? 'banner-crimson' : 'banner-signal'}`}
          role="status"
        >
          {feedback.text}
        </div>
      )}

      <div className="two-col">
        <section className="panel stack" aria-label="Start agent run">
          <div className="panel-header">
            <h2>Trigger a ticket tool run</h2>
            <span className="tag">{persona.title}</span>
          </div>

          <div className="prompt-chips">
            {AGENT_PRESETS.map((p) => (
              <button
                key={p}
                type="button"
                className="btn btn-sm"
                disabled={running || paused}
                onClick={() => {
                  setPrompt(p);
                  void handleStartRun(p);
                }}
              >
                {p}
              </button>
            ))}
          </div>

          <form
            className="stack"
            onSubmit={(e) => {
              e.preventDefault();
              void handleStartRun(prompt);
            }}
          >
            <label htmlFor="agent-prompt" style={{ fontWeight: 500 }}>
              Tool request
            </label>
            <textarea
              id="agent-prompt"
              className="textarea"
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              disabled={running || paused}
            />
            <div>
              <button
                type="submit"
                className="btn btn-primary"
                disabled={running || paused || !prompt.trim()}
              >
                {running ? 'Running agent...' : 'Run agent'}
              </button>
            </div>
          </form>

          {lastRun && (
            <div
              className="stack"
              style={{ paddingTop: '16px', borderTop: '1px solid var(--color-rule)' }}
            >
              <div className="row" style={{ justifyContent: 'space-between' }}>
                <h3>Run timeline</h3>
                <span
                  className={`tag ${
                    lastRun.state === 'completed'
                      ? 'tag-signal'
                      : lastRun.state === 'error'
                        ? 'tag-crimson'
                        : ''
                  }`}
                >
                  {lastRun.state}
                </span>
              </div>

              <div className="kv-grid">
                <div className="kv-cell">
                  <div className="kv-label">Run ID</div>
                  <div className="mono">{lastRun.run_id.slice(0, 14)}</div>
                </div>
                <div className="kv-cell">
                  <div className="kv-label">Steps executed</div>
                  <div className="kv-value">{lastRun.steps_used}</div>
                </div>
              </div>

              {lastRun.message && (
                <div className="message-body" style={{ padding: '10px 12px', background: 'var(--color-ground)' }}>
                  {lastRun.message}
                </div>
              )}

              {lastRun.approval && (
                <div className="stack" style={{ padding: '12px', border: '1px solid var(--color-signal)', borderRadius: '4px' }}>
                  <div className="row" style={{ justifyContent: 'space-between' }}>
                    <strong>Pending tool call: {lastRun.approval.tool}</strong>
                    <span className="tag">
                      Approver roles: {lastRun.approval.approver_roles.join(', ')}
                    </span>
                  </div>
                  <div>
                    <div className="kv-label">Arguments</div>
                    <pre className="hash-block" style={{ margin: 0 }}>
                      {JSON.stringify(lastRun.approval.arguments, null, 2)}
                    </pre>
                  </div>
                  <div>
                    <div className="kv-label">SHA-256 argument hash (bound to approval)</div>
                    <div className="hash-block">{lastRun.approval.args_hash}</div>
                  </div>
                  <div className="row">
                    <button
                      type="button"
                      className="btn btn-danger btn-sm"
                      onClick={() => void handleDecision(lastRun.approval!, 'approve')}
                    >
                      Attempt self-approval (must be refused)
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </section>

        <section className="panel stack" aria-label="Pending approvals queue">
          <div className="panel-header">
            <h2>Pending approvals queue</h2>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => void refreshApprovals()}
              disabled={loadingApprovals || !persona.canApproveClose}
            >
              Refresh
            </button>
          </div>

          {!persona.canApproveClose ? (
            <div className="stack">
              <p className="muted">
                Current persona (<strong>{persona.title}</strong>) cannot review approvals. Switch
                to <strong>Ivy Patel (IT Agent)</strong> or <strong>Ada Okafor (IT Admin)</strong>{' '}
                in the top bar to approve or reject pending requests.
              </p>
            </div>
          ) : (
            <>
              <div>
                <label htmlFor="approval-reason" style={{ fontWeight: 500, display: 'block', marginBottom: '6px' }}>
                  Decision reason (recorded in audit log)
                </label>
                <input
                  id="approval-reason"
                  type="text"
                  className="input"
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                />
              </div>

              {approvals.length === 0 ? (
                <p className="muted">
                  No pending approvals awaiting your role. Trigger "Close ticket T-3" as Alice
                  (Employee), then switch to Ivy (IT Agent) to see it here.
                </p>
              ) : (
                <div className="stack">
                  {approvals.map((item) => (
                    <div
                      key={item.approval_id}
                      className="stack"
                      style={{
                        padding: '12px',
                        border: '1px solid var(--color-rule-strong)',
                        borderRadius: '4px',
                      }}
                    >
                      <div className="row" style={{ justifyContent: 'space-between' }}>
                        <strong>{item.tool}</strong>
                        <span className="tag">Requested by {item.requested_by}</span>
                      </div>
                      <pre className="hash-block" style={{ margin: 0 }}>
                        {JSON.stringify(item.arguments)}
                      </pre>
                      <div className="hash-block">args_hash: {item.args_hash}</div>
                      <div className="row">
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          onClick={() => void handleDecision(item, 'approve')}
                        >
                          Approve &amp; execute
                        </button>
                        <button
                          type="button"
                          className="btn btn-danger btn-sm"
                          onClick={() => void handleDecision(item, 'reject')}
                        >
                          Reject
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}
        </section>
      </div>
    </div>
  );
}
