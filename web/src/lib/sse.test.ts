import { describe, expect, it } from 'vitest';
import {
  decodeStreamEvent,
  initialStreamState,
  reduceStreamEvent,
  SseParser,
} from './sse';

describe('SseParser', () => {
  it('reassembles events split across arbitrary UTF-8 chunks and ignores heartbeats', () => {
    const parser = new SseParser();
    const part1 = parser.push(': heartbeat\n\nevent: token\nda');
    expect(part1).toHaveLength(0);

    const part2 = parser.push('ta: {"type":"token","run_id":"r1","seq":1,"text":"Hello "}\n\n');
    expect(part2).toHaveLength(1);
    const ev1 = decodeStreamEvent(part2[0]!);
    expect(ev1).toEqual({ type: 'token', run_id: 'r1', seq: 1, text: 'Hello ' });

    const part3 = parser.push(
      'event: done\r\ndata: {"type":"done","run_id":"r1","seq":2,"status":"completed","usage":{"prompt_tokens":5,"completion_tokens":2,"total_tokens":7,"cost_estimate_usd":null},"citations":[]}\r\n\r\n',
    );
    expect(part3).toHaveLength(1);
    expect(decodeStreamEvent(part3[0]!)?.type).toBe('done');
  });

  it('ignores malformed JSON payloads without throwing', () => {
    const parser = new SseParser();
    const blocks = parser.push('event: token\ndata: not-json\n\n');
    expect(blocks).toHaveLength(1);
    expect(decodeStreamEvent(blocks[0]!)).toBeNull();
  });
});

describe('reduceStreamEvent', () => {
  it('accumulates tokens, handles retract, degraded warning, and done citations', () => {
    let s = initialStreamState();
    s = reduceStreamEvent(s, {
      type: 'warning',
      run_id: 'r1',
      seq: 0,
      code: 'retrieval_unavailable',
      message: 'Document search unavailable',
    });
    s = reduceStreamEvent(s, { type: 'token', run_id: 'r1', seq: 1, text: 'Secret leak' });
    s = reduceStreamEvent(s, {
      type: 'retract',
      run_id: 'r1',
      seq: 2,
      reason: 'pii.ssn',
      replacement_text: 'This response was withdrawn.',
    });
    s = reduceStreamEvent(s, {
      type: 'done',
      run_id: 'r1',
      seq: 3,
      status: 'blocked',
      usage: { prompt_tokens: 10, completion_tokens: 4, total_tokens: 14, cost_estimate_usd: 0.001 },
      citations: [
        {
          number: 1,
          doc_id: 'd1',
          chunk_id: 'c1',
          title: 'Leave Policy',
          source: 'hr/leave.md',
          heading: 'Annual Leave',
        },
      ],
    });

    expect(s.warnings).toHaveLength(1);
    expect(s.retractedReason).toBe('pii.ssn');
    expect(s.text).toBe('This response was withdrawn.');
    expect(s.status).toBe('blocked');
    expect(s.streaming).toBe(false);
    expect(s.citations).toHaveLength(1);
  });

  it('marks I-dont-know refusals and stream errors accurately', () => {
    let idk = initialStreamState();
    idk = reduceStreamEvent(idk, {
      type: 'token',
      run_id: 'r2',
      seq: 1,
      text: "I don't have enough information in the documents I can access to answer that.",
    });
    expect(idk.isIdk).toBe(true);

    let errState = initialStreamState();
    errState = reduceStreamEvent(errState, {
      type: 'error',
      run_id: 'r3',
      seq: 1,
      code: 'stream_interrupted',
      message: 'Stream interrupted.',
    });
    expect(errState.streaming).toBe(false);
    expect(errState.status).toBe('error');
    expect(errState.error?.code).toBe('stream_interrupted');
  });
});
