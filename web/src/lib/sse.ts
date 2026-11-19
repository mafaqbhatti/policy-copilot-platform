/**
 * Typed SSE parser and stream event reducer for POST /v1/chat/stream.
 * Uses fetch + ReadableStream because EventSource cannot send an Authorization header.
 */

export interface CitationInfo {
  number: number;
  doc_id: string;
  chunk_id: string;
  title: string;
  source: string;
  heading: string;
  snippet?: string;
}

export interface DoneUsage {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost_estimate_usd: number | null;
}

export type StreamEvent =
  | { type: 'token'; run_id: string; seq: number; text: string }
  | { type: 'retract'; run_id: string; seq: number; reason: string; replacement_text: string }
  | { type: 'warning'; run_id: string; seq: number; code: string; message: string }
  | { type: 'tool_call'; run_id: string; seq: number; call_id: string; tool: string; arguments: Record<string, unknown> }
  | { type: 'error'; run_id: string; seq: number; code: string; message: string }
  | {
      type: 'done';
      run_id: string;
      seq: number;
      status: 'completed' | 'blocked' | 'error' | 'cancelled';
      usage: DoneUsage;
      citations: CitationInfo[];
    };

export interface StreamTurnState {
  runId: string;
  text: string;
  streaming: boolean;
  status: 'streaming' | 'completed' | 'blocked' | 'error' | 'cancelled';
  retractedReason: string | null;
  warnings: Array<{ code: string; message: string }>;
  error: { code: string; message: string } | null;
  citations: CitationInfo[];
  usage: DoneUsage | null;
  isIdk: boolean;
}

export const NO_ANSWER_FRAGMENT = "i don't have enough information";

export function initialStreamState(): StreamTurnState {
  return {
    runId: '',
    text: '',
    streaming: true,
    status: 'streaming',
    retractedReason: null,
    warnings: [],
    error: null,
    citations: [],
    usage: null,
    isIdk: false,
  };
}

/**
 * Pure reducer applying one server-sent event to a streamed turn state.
 */
export function reduceStreamEvent(state: StreamTurnState, event: StreamEvent): StreamTurnState {
  const runId = event.run_id || state.runId;
  switch (event.type) {
    case 'token': {
      const nextText = state.text + event.text;
      return {
        ...state,
        runId,
        text: nextText,
        isIdk: nextText.toLowerCase().includes(NO_ANSWER_FRAGMENT),
      };
    }
    case 'retract': {
      return {
        ...state,
        runId,
        text: event.replacement_text,
        retractedReason: event.reason,
        isIdk: false,
      };
    }
    case 'warning': {
      return {
        ...state,
        runId,
        warnings: [...state.warnings, { code: event.code, message: event.message }],
      };
    }
    case 'error': {
      return {
        ...state,
        runId,
        status: 'error',
        streaming: false,
        error: { code: event.code, message: event.message },
      };
    }
    case 'done': {
      return {
        ...state,
        runId,
        streaming: false,
        status: event.status,
        usage: event.usage,
        citations: event.citations ?? [],
        isIdk: state.text.toLowerCase().includes(NO_ANSWER_FRAGMENT),
      };
    }
    case 'tool_call': {
      return { ...state, runId };
    }
  }
}

export interface ParsedSseBlock {
  eventName: string;
  data: string;
}

/**
 * Stateful chunk parser turning arbitrary UTF-8 stream chunks into complete SSE event blocks.
 */
export class SseParser {
  private buffer = '';

  push(chunk: string): ParsedSseBlock[] {
    this.buffer += chunk.replace(/\r\n/g, '\n');
    const blocks: ParsedSseBlock[] = [];
    let sepIndex = this.buffer.indexOf('\n\n');
    while (sepIndex !== -1) {
      const raw = this.buffer.slice(0, sepIndex);
      this.buffer = this.buffer.slice(sepIndex + 2);
      const parsed = parseSseBlock(raw);
      if (parsed) {
        blocks.push(parsed);
      }
      sepIndex = this.buffer.indexOf('\n\n');
    }
    return blocks;
  }

  flush(): ParsedSseBlock[] {
    if (!this.buffer.trim()) {
      this.buffer = '';
      return [];
    }
    const parsed = parseSseBlock(this.buffer);
    this.buffer = '';
    return parsed ? [parsed] : [];
  }
}

function parseSseBlock(raw: string): ParsedSseBlock | null {
  let eventName = 'message';
  const dataLines: string[] = [];
  for (const line of raw.split('\n')) {
    if (!line || line.startsWith(':')) {
      continue; // heartbeat comment or blank line
    }
    if (line.startsWith('event:')) {
      eventName = line.slice(6).trim();
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trimStart());
    }
  }
  if (dataLines.length === 0) {
    return null;
  }
  return { eventName, data: dataLines.join('\n') };
}

export function decodeStreamEvent(block: ParsedSseBlock): StreamEvent | null {
  try {
    const parsed = JSON.parse(block.data) as Record<string, unknown>;
    const type = typeof parsed.type === 'string' ? parsed.type : block.eventName;
    if (
      type === 'token' ||
      type === 'retract' ||
      type === 'warning' ||
      type === 'tool_call' ||
      type === 'error' ||
      type === 'done'
    ) {
      return { ...parsed, type } as StreamEvent;
    }
    return null;
  } catch {
    return null;
  }
}
