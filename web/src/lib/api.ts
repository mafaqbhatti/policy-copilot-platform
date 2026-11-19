import { buildAuthHeaders, signInAsPersona, type AuthMode, type SessionState } from './auth';
import type { Persona, PersonaKey } from './personas';
import { decodeStreamEvent, SseParser, type CitationInfo, type StreamEvent } from './sse';

export interface PublicConfig {
  demo_mode: boolean;
  synthetic_data: boolean;
  demo_paused: boolean;
  auth_mode: AuthMode;
  max_input_chars: number;
  max_output_tokens: number | null;
  daily_token_quota: number;
  tenant_daily_token_budget: number;
  conversation_retention_days: number;
  notice: string;
}

export interface ChatResponse {
  run_id: string;
  conversation_id: string;
  message: string;
  provider: string;
  model: string;
  finish_reason: string;
  usage: { prompt_tokens: number; completion_tokens: number; total_tokens: number };
  cost_estimate_usd: number | null;
  cost_is_estimate: boolean;
  citations: CitationInfo[];
  warnings: string[];
  cache: string | null;
}

export interface ApprovalItem {
  approval_id: string;
  run_id: string;
  tool: string;
  arguments: Record<string, unknown>;
  args_hash: string;
  requested_by: string;
  approver_roles: string[];
  status: string;
  expires_at: string;
  decided_by: string;
}

export interface AgentRunOut {
  run_id: string;
  conversation_id: string;
  state: string;
  message: string;
  error_code: string;
  steps_used: number;
  approval: ApprovalItem | null;
  citations: CitationInfo[];
  warnings: string[];
}

export interface AuditEntry {
  audit_id: string;
  ts: string;
  actor_id: string;
  actor_roles: string[];
  action: string;
  resource: string;
  decision: string;
  rule_id: string;
  run_id: string;
  args_hash: string;
  trace_id: string;
  detail: Record<string, unknown>;
}

export interface WindowMetrics {
  window: string;
  traffic_source: 'visitor' | 'probe';
  n: number;
  error_rate: number | null;
  latency_ms: { p50: number | null; p95: number | null; p99: number | null };
  ttft_ms: { n: number; p50: number | null; p95: number | null };
  estimated_cost_per_request_usd: number | null;
  cost_is_estimate: boolean;
  cache_hit_rate: number | null;
  fallback_rate: number | null;
  guardrail_actions: Record<string, number>;
  approvals: { count: number; median_wait_s: number | null };
  idk_rate: number | null;
}

export interface PublicStats {
  generated_at: string;
  cost_is_estimate: boolean;
  dropped_events: number;
  windows: {
    '24h': { visitor: WindowMetrics; probe: WindowMetrics };
    '7d': { visitor: WindowMetrics; probe: WindowMetrics };
  };
}

export interface LiveEvalReport {
  filename: string;
  date: string;
  generated_at: string | null;
  provider: string | null;
  models: Record<string, unknown>;
  config: Record<string, unknown>;
  suites: Record<string, Record<string, number>>;
  retrieval_sweep: Array<Record<string, unknown>>;
  negative_controls: Record<string, unknown>;
  gate_passed: boolean | null;
}

export interface PublicEvals {
  live_measured: boolean;
  latest_live: LiveEvalReport | null;
  live_reports: LiveEvalReport[];
  offline_baseline: { note?: string; metrics?: Record<string, Record<string, number>> } | null;
  negative_controls: {
    offline: {
      source: string;
      broken_acl: { description: string; cases: number; leaks_detected: number; test: string };
      broken_prompt: {
        description: string;
        contract_pass_rate: number;
        citation_validity: number;
        gate_exit_code: number;
        command: string;
      };
    };
    live: Record<string, unknown> | null;
  };
}

export class ApiError extends Error {
  status: number;
  code: string | null;
  retryAfter: string | null;

  constructor(status: number, message: string, code: string | null = null, retryAfter: string | null = null) {
    super(message);
    this.status = status;
    this.code = code;
    this.retryAfter = retryAfter;
  }
}

export function getApiBaseUrl(): string {
  const raw = (import.meta.env.VITE_API_URL as string | undefined) ?? 'http://127.0.0.1:8000';
  return raw.replace(/\/+$/, '');
}

async function parseError(resp: Response): Promise<ApiError> {
  let detail = `HTTP ${resp.status}`;
  let code: string | null = null;
  try {
    const body = (await resp.json()) as { detail?: string; code?: string };
    if (body.detail) detail = body.detail;
    if (body.code) code = body.code;
  } catch {
    // fallback to status
  }
  return new ApiError(resp.status, detail, code, resp.headers.get('retry-after'));
}

export async function fetchHealth(signal?: AbortSignal): Promise<boolean> {
  const resp = await fetch(`${getApiBaseUrl()}/healthz`, { signal });
  return resp.ok;
}

export async function fetchPublicConfig(signal?: AbortSignal): Promise<PublicConfig> {
  const resp = await fetch(`${getApiBaseUrl()}/v1/public/config`, { signal });
  if (!resp.ok) throw await parseError(resp);
  return (await resp.json()) as PublicConfig;
}

export async function fetchPublicStats(): Promise<PublicStats> {
  const resp = await fetch(`${getApiBaseUrl()}/v1/public/stats`);
  if (!resp.ok) throw await parseError(resp);
  return (await resp.json()) as PublicStats;
}

export async function fetchPublicEvals(): Promise<PublicEvals> {
  const resp = await fetch(`${getApiBaseUrl()}/v1/public/evals`);
  if (!resp.ok) throw await parseError(resp);
  return (await resp.json()) as PublicEvals;
}

export async function postChat(
  session: SessionState,
  message: string,
  conversationId?: string,
  overridePersona?: Persona,
): Promise<ChatResponse> {
  const headers = await resolvePersonaHeaders(session, overridePersona);
  const resp = await fetch(`${getApiBaseUrl()}/v1/chat`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...headers },
    body: JSON.stringify({ message, conversation_id: conversationId ?? null }),
  });
  if (!resp.ok) throw await parseError(resp);
  return (await resp.json()) as ChatResponse;
}

export async function streamChat(params: {
  session: SessionState;
  message: string;
  conversationId?: string;
  signal: AbortSignal;
  onEvent: (event: StreamEvent) => void;
}): Promise<void> {
  const { session, message, conversationId, signal, onEvent } = params;
  const resp = await fetch(`${getApiBaseUrl()}/v1/chat/stream`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      ...buildAuthHeaders(session),
    },
    body: JSON.stringify({ message, conversation_id: conversationId ?? null }),
    signal,
  });
  if (!resp.ok) {
    throw await parseError(resp);
  }
  if (!resp.body) {
    throw new ApiError(500, 'Streaming response body was empty.');
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder('utf-8');
  const parser = new SseParser();

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      const text = decoder.decode(value, { stream: true });
      for (const block of parser.push(text)) {
        const ev = decodeStreamEvent(block);
        if (ev) onEvent(ev);
      }
    }
    const tail = decoder.decode();
    for (const block of [...parser.push(tail), ...parser.flush()]) {
      const ev = decodeStreamEvent(block);
      if (ev) onEvent(ev);
    }
  } finally {
    reader.releaseLock();
  }
}

export async function startAgentRun(
  session: SessionState,
  message: string,
  overridePersona?: Persona,
): Promise<AgentRunOut> {
  const headers = await resolvePersonaHeaders(session, overridePersona);
  const resp = await fetch(`${getApiBaseUrl()}/v1/agent/runs`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...headers },
    body: JSON.stringify({ message }),
  });
  if (!resp.ok) throw await parseError(resp);
  return (await resp.json()) as AgentRunOut;
}

export async function listApprovals(session: SessionState): Promise<ApprovalItem[]> {
  const resp = await fetch(`${getApiBaseUrl()}/v1/approvals`, {
    headers: buildAuthHeaders(session),
  });
  if (!resp.ok) throw await parseError(resp);
  return (await resp.json()) as ApprovalItem[];
}

export async function decideApproval(
  session: SessionState,
  approvalId: string,
  decision: 'approve' | 'reject',
  argsHash: string,
  reason: string,
  overridePersona?: Persona,
): Promise<AgentRunOut> {
  const headers = await resolvePersonaHeaders(session, overridePersona);
  const resp = await fetch(`${getApiBaseUrl()}/v1/approvals/${encodeURIComponent(approvalId)}/decision`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...headers },
    body: JSON.stringify({ decision, args_hash: argsHash, reason }),
  });
  if (!resp.ok) throw await parseError(resp);
  return (await resp.json()) as AgentRunOut;
}

export async function fetchAuditLog(
  session: SessionState,
  limit = 20,
  overridePersona?: Persona,
): Promise<AuditEntry[]> {
  const headers = await resolvePersonaHeaders(session, overridePersona);
  const resp = await fetch(`${getApiBaseUrl()}/v1/admin/audit?limit=${limit}`, { headers });
  if (!resp.ok) throw await parseError(resp);
  return (await resp.json()) as AuditEntry[];
}

export async function resetDemoTenant(session: SessionState): Promise<{ tenant_id: string; reset: Record<string, number> }> {
  const resp = await fetch(`${getApiBaseUrl()}/v1/admin/demo/reset`, {
    method: 'POST',
    headers: buildAuthHeaders(session),
  });
  if (!resp.ok) throw await parseError(resp);
  return (await resp.json()) as { tenant_id: string; reset: Record<string, number> };
}

async function resolvePersonaHeaders(
  session: SessionState,
  overridePersona?: Persona,
): Promise<Record<string, string>> {
  if (!overridePersona) {
    return buildAuthHeaders(session);
  }
  if (session.mode === 'dev_header') {
    return buildAuthHeaders(session, overridePersona);
  }
  const signed = await signInAsPersona(overridePersona.key as PersonaKey, 'oidc');
  if (!signed.signedIn || !signed.accessToken) {
    throw new ApiError(401, signed.error ?? `Unable to authenticate as ${overridePersona.title}`);
  }
  return { Authorization: `Bearer ${signed.accessToken}` };
}
