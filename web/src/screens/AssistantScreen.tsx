import { useEffect, useRef, useState } from 'react';
import { RedactionBar } from '../components/RedactionBar';
import { SignInGate } from '../components/SignInGate';
import { useApp } from '../context/AppContext';
import { ApiError, streamChat } from '../lib/api';
import { evaluateRedaction, type RedactionNotice } from '../lib/redaction';
import {
  initialStreamState,
  reduceStreamEvent,
  type CitationInfo,
  type StreamTurnState,
} from '../lib/sse';

interface TurnEntry {
  id: string;
  question: string;
  personaTitle: string;
  roles: string[];
  state: StreamTurnState;
  redaction: RedactionNotice | null;
}

export function AssistantScreen() {
  const { config, session, setQuotaError } = useApp();
  const [input, setInput] = useState('');
  const [turns, setTurns] = useState<TurnEntry[]>([]);
  const [conversationId, setConversationId] = useState<string | undefined>(undefined);
  const [selectedCitation, setSelectedCitation] = useState<CitationInfo | null>(null);
  const [streamingTurnId, setStreamingTurnId] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  // Strictly isolate conversation UI state per authenticated persona & wipe on sign-out.
  useEffect(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setTurns([]);
    setConversationId(undefined);
    setSelectedCitation(null);
    setStreamingTurnId(null);
    setInput('');
  }, [session.persona?.key, session.signedIn]);

  if (!session.signedIn || !session.persona) {
    return <SignInGate />;
  }

  const persona = session.persona;
  const paused = Boolean(config?.demo_paused);

  const sendPrompt = async (promptText: string) => {
    const trimmed = promptText.trim();
    if (!trimmed || streamingTurnId || paused) return;

    const turnId = `turn-${Date.now()}`;
    const initial = initialStreamState();
    const entry: TurnEntry = {
      id: turnId,
      question: trimmed,
      personaTitle: persona.title,
      roles: persona.roles,
      state: initial,
      redaction: null,
    };

    setTurns((prev) => [...prev, entry]);
    setInput('');
    setStreamingTurnId(turnId);

    const ctrl = new AbortController();
    abortRef.current = ctrl;

    let current = initial;
    try {
      await streamChat({
        session,
        message: trimmed,
        conversationId,
        signal: ctrl.signal,
        onEvent: (ev) => {
          current = reduceStreamEvent(current, ev);
          const redaction = !current.streaming
            ? evaluateRedaction({
                question: trimmed,
                answerText: current.text,
                citationsCount: current.citations.length,
                citationSources: current.citations.map((c) => c.source),
                userRoles: persona.roles,
              })
            : null;
          setTurns((prev) =>
            prev.map((t) => (t.id === turnId ? { ...t, state: current, redaction } : t)),
          );
          if (!current.streaming && current.citations.length > 0) {
            setSelectedCitation(current.citations[0] ?? null);
          }
        },
      });
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') {
        current = { ...current, streaming: false, status: 'cancelled' };
      } else if (err instanceof ApiError) {
        if (err.status === 429) {
          setQuotaError({ message: err.message, retryAfter: err.retryAfter });
        }
        current = {
          ...current,
          streaming: false,
          status: 'error',
          error: { code: err.code ?? `http_${err.status}`, message: err.message },
        };
      } else {
        current = {
          ...current,
          streaming: false,
          status: 'error',
          error: { code: 'network_error', message: 'Stream connection failed.' },
        };
      }
      setTurns((prev) => prev.map((t) => (t.id === turnId ? { ...t, state: current } : t)));
    } finally {
      abortRef.current = null;
      setStreamingTurnId(null);
    }
  };

  const stopStream = () => {
    abortRef.current?.abort();
  };

  return (
    <div>
      <div className="screen-header">
        <div>
          <h1>Policy Assistant</h1>
          <p className="screen-sub">
            Streamed answers grounded in role-filtered company policies with validated citations.
            Each persona has an isolated session.
          </p>
        </div>
        <div className="row">
          <span className="tag tag-signal">
            {persona.name} ({persona.title})
          </span>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              setTurns([]);
              setConversationId(undefined);
              setSelectedCitation(null);
            }}
            disabled={Boolean(streamingTurnId)}
          >
            New thread
          </button>
        </div>
      </div>

      <div className="split-grid">
        <section className="panel" aria-label="Conversation">
          <div className="prompt-deck" aria-label={`Suggested test prompts for ${persona.title}`}>
            <div className="prompt-deck-title">
              Suggested prompts for {persona.title} (allowed policies, role boundary, unanswerable, and guardrail)
            </div>
            <div className="prompt-chips">
              {persona.prompts.map((item) => (
                <button
                  key={`${persona.key}-${item.text}`}
                  type="button"
                  className="prompt-chip"
                  disabled={Boolean(streamingTurnId) || paused}
                  onClick={() => void sendPrompt(item.text)}
                >
                  <span className={`chip-kind chip-kind-${item.kind}`}>{item.badge}</span>
                  <span>{item.text}</span>
                </button>
              ))}
            </div>
          </div>

          <div className="message-list" aria-live="polite">
            {turns.length === 0 ? (
              <p className="muted">
                Signed in as <strong>{persona.name} ({persona.title})</strong>. Choose any test
                prompt above or type your own policy question. Switching personas or signing out
                clears the thread so conversations stay strictly isolated.
              </p>
            ) : (
              turns.map((turn) => (
                <article key={turn.id} className="message-item">
                  <div className="user-bubble">
                    <div className="message-role">You ({turn.personaTitle})</div>
                    <div className="message-body">{turn.question}</div>
                  </div>

                  <div className="row" style={{ marginBottom: '6px' }}>
                    <span className="message-role" style={{ marginBottom: 0 }}>
                      Assistant
                    </span>
                    {turn.state.streaming && <span className="tag tag-signal">Streaming</span>}
                    {turn.state.status === 'cancelled' && <span className="tag">Stopped by user</span>}
                    {turn.state.status === 'blocked' && <span className="tag tag-crimson">Blocked</span>}
                    {turn.state.isIdk && <span className="tag">Unanswerable / I don’t know</span>}
                  </div>

                  {turn.state.warnings.map((w, idx) => (
                    <div key={idx} className="banner banner-crimson" role="status">
                      <div className="banner-title">Degraded retrieval ({w.code})</div>
                      <div>{w.message}</div>
                    </div>
                  ))}

                  {turn.state.retractedReason && (
                    <div className="banner banner-crimson" role="status">
                      <div className="banner-title">Output retracted ({turn.state.retractedReason})</div>
                      <div>Earlier streamed text was withdrawn by the output guardrail.</div>
                    </div>
                  )}

                  {turn.state.text && <div className="message-body">{turn.state.text}</div>}

                  {turn.redaction && <RedactionBar notice={turn.redaction} />}

                  {turn.state.error && (
                    <div className="banner banner-crimson" role="alert" style={{ marginTop: '10px' }}>
                      <div className="banner-title">Stream error ({turn.state.error.code})</div>
                      <div>{turn.state.error.message}</div>
                    </div>
                  )}

                  {turn.state.citations.length > 0 && (
                    <div className="citation-list" aria-label="Citations">
                      {turn.state.citations.map((cite) => (
                        <button
                          key={`${turn.id}-${cite.number}`}
                          type="button"
                          className="citation-btn"
                          onClick={() => setSelectedCitation(cite)}
                        >
                          [{cite.number}] {cite.title || cite.source}
                        </button>
                      ))}
                    </div>
                  )}

                  {turn.state.usage && !turn.state.streaming && (
                    <div className="muted" style={{ fontSize: '0.8125rem', marginTop: '8px' }}>
                      Run <code className="mono">{turn.state.runId.slice(0, 12)}</code>{' '}
                      Tokens: {turn.state.usage.total_tokens}
                      {turn.state.usage.cost_estimate_usd !== null
                        ? ` (estimated cost $${turn.state.usage.cost_estimate_usd.toFixed(6)})`
                        : ''}
                    </div>
                  )}
                </article>
              ))
            )}
          </div>

          <form
            className="composer"
            onSubmit={(e) => {
              e.preventDefault();
              void sendPrompt(input);
            }}
          >
            <label htmlFor="assistant-input" style={{ fontWeight: 500 }}>
              Policy question
            </label>
            <textarea
              id="assistant-input"
              className="textarea"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="Ask about leave, VPN, passwords, data classification, or executive policies..."
              disabled={Boolean(streamingTurnId) || paused}
              maxLength={config?.max_input_chars ?? 8000}
            />
            <div className="composer-actions">
              <span className="muted" style={{ fontSize: '0.8125rem' }}>
                {input.length} / {config?.max_input_chars ?? 8000} chars
              </span>
              <div className="row">
                {streamingTurnId && (
                  <button type="button" className="btn btn-danger" onClick={stopStream}>
                    Stop streaming
                  </button>
                )}
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={!input.trim() || Boolean(streamingTurnId) || paused}
                >
                  Send
                </button>
              </div>
            </div>
          </form>
        </section>

        <aside className="panel" aria-label="Evidence and access drawer">
          <div className="panel-header">
            <h2>Evidence &amp; source passage</h2>
          </div>

          {selectedCitation ? (
            <div className="stack">
              <div className="row">
                <span className="tag tag-signal">Citation [{selectedCitation.number}]</span>
                <span className="mono muted">{selectedCitation.source}</span>
              </div>
              <div>
                <strong>{selectedCitation.title || selectedCitation.source}</strong>
                {selectedCitation.heading && (
                  <div className="muted" style={{ fontSize: '0.875rem' }}>
                    Section: {selectedCitation.heading}
                  </div>
                )}
              </div>
              {selectedCitation.snippet ? (
                <blockquote
                  style={{
                    margin: 0,
                    padding: '10px 12px',
                    background: 'var(--color-aqua-soft)',
                    borderLeft: '3px solid var(--color-signal)',
                    fontSize: '0.875rem',
                  }}
                >
                  {selectedCitation.snippet}
                </blockquote>
              ) : (
                <div className="hash-block">
                  Source: {selectedCitation.source}
                  {'\n'}Chunk ID: {selectedCitation.chunk_id}
                </div>
              )}
            </div>
          ) : (
            <p className="muted">
              Select a numbered citation on any answer to inspect the retrieved document provenance
              and section heading.
            </p>
          )}

          <div
            style={{
              marginTop: '20px',
              paddingTop: '16px',
              borderTop: '1px solid var(--color-rule)',
            }}
          >
            <h3 style={{ fontSize: '0.9375rem', marginBottom: '8px' }}>Active access scope</h3>
            <p className="muted" style={{ fontSize: '0.875rem' }}>
              Documents are filtered by <code className="mono">tenant_id</code> and{' '}
              <code className="mono">chunk_roles</code> inside the SQL query before retrieval.
            </p>
            {persona.canSeeExecDocs ? (
              <div className="banner banner-signal" style={{ marginTop: '10px', marginBottom: 0 }}>
                <div className="banner-title">Executive corpus unlocked</div>
                <div style={{ fontSize: '0.875rem' }}>
                  Current persona ({persona.title}) holds the <code className="mono">exec</code>{' '}
                  role and can retrieve restricted reorganization &amp; compensation docs.
                </div>
              </div>
            ) : (
              <div className="redaction-bar" style={{ marginTop: '10px' }}>
                <div className="redaction-stamp">Executive corpus hidden</div>
                <div className="redaction-detail">
                  Current persona ({persona.title}) does not hold the exec role.
                </div>
              </div>
            )}
          </div>
        </aside>
      </div>
    </div>
  );
}
