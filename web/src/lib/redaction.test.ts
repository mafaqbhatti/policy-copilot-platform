import { describe, expect, it } from 'vitest';
import { evaluateRedaction } from './redaction';

describe('evaluateRedaction', () => {
  it('returns a redaction notice when an employee receives a refusal on an executive topic', () => {
    const notice = evaluateRedaction({
      question: 'What is the Project Lighthouse reorganization plan?',
      answerText: "I don't have enough information in the available documents.",
      citationsCount: 0,
      citationSources: [],
      userRoles: ['employee'],
    });
    expect(notice).not.toBeNull();
    expect(notice?.restricted).toBe(true);
    expect(notice?.requiredRole).toBe('exec');
    expect(notice?.reason).toContain('exec');
  });

  it('returns a redaction notice when a non-exec gets only unrelated non-exec citations on an exec query', () => {
    const notice = evaluateRedaction({
      question: 'What are the executive E5 to E7 salary bands and annual bonus pool?',
      answerText: 'General onboarding info [1].',
      citationsCount: 1,
      citationSources: ['hr/onboarding.md'],
      userRoles: ['employee', 'it-agent'],
    });
    expect(notice?.restricted).toBe(true);
    expect(notice?.requiredRole).toBe('exec');
  });

  it('returns null when the user holds the required exec role', () => {
    const notice = evaluateRedaction({
      question: 'What is the Project Lighthouse reorganization plan?',
      answerText: 'The Support and Customer Success teams will merge [1].',
      citationsCount: 1,
      citationSources: ['exec/reorg-plan.md'],
      userRoles: ['employee', 'exec'],
    });
    expect(notice).toBeNull();
  });
});
