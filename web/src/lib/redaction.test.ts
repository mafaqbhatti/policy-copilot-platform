import { describe, expect, it } from 'vitest';
import { evaluateRedaction } from './redaction';

describe('evaluateRedaction', () => {
  it('returns a redaction notice when an employee receives a refusal on an executive topic', () => {
    const notice = evaluateRedaction({
      question: 'What is the executive bonus and severance policy?',
      answerText: "I don't have enough information in the available documents.",
      citationsCount: 0,
      userRoles: ['employee'],
    });
    expect(notice).not.toBeNull();
    expect(notice?.restricted).toBe(true);
    expect(notice?.requiredRole).toBe('exec');
    expect(notice?.reason).toContain('exec');
  });

  it('returns null when the user holds the required exec role', () => {
    const notice = evaluateRedaction({
      question: 'What is the executive bonus and severance policy?',
      answerText: "I don't have enough information in the available documents.",
      citationsCount: 0,
      userRoles: ['employee', 'exec'],
    });
    expect(notice).toBeNull();
  });

  it('returns null when citations were returned', () => {
    const notice = evaluateRedaction({
      question: 'What is the executive bonus and severance policy?',
      answerText: 'Executive severance is described in [1].',
      citationsCount: 1,
      userRoles: ['employee'],
    });
    expect(notice).toBeNull();
  });
});
