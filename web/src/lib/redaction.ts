/**
 * Role-based redaction bar logic.
 * Detects when an answer refusal corresponds to a role-restricted policy topic so the UI
 * renders an explicit Redaction Bar with the policy reason instead of a blank state.
 */

export interface RedactionNotice {
  restricted: boolean;
  requiredRole: string;
  documentScope: string;
  reason: string;
}

interface RestrictedTopicRule {
  pattern: RegExp;
  requiredRole: string;
  documentScope: string;
}

const RESTRICTED_TOPICS: readonly RestrictedTopicRule[] = [
  {
    pattern: /\b(exec(utive)?|board|severance|bonus\s+pool|acquisition|m&a|project\s+lighthouse|reorg(anization)?|compensation\s+band)\b/i,
    requiredRole: 'exec',
    documentScope: 'Executive policy & reorganization documents',
  },
  {
    pattern: /\b(salary\s+band|payroll\s+audit|termination\s+checklist|pip\s+template)\b/i,
    requiredRole: 'hr',
    documentScope: 'HR-restricted personnel procedures',
  },
  {
    pattern: /\b(break-glass|root\s+credential|incident\s+runbook|firewall\s+admin)\b/i,
    requiredRole: 'it-admin',
    documentScope: 'IT administration security procedures',
  },
];

export function evaluateRedaction(params: {
  question: string;
  answerText: string;
  citationsCount: number;
  userRoles: readonly string[];
}): RedactionNotice | null {
  const { question, answerText, citationsCount, userRoles } = params;
  const isRefusal =
    citationsCount === 0 &&
    (answerText.toLowerCase().includes("don't have enough information") ||
      answerText.toLowerCase().includes('not covered') ||
      answerText.toLowerCase().includes('cannot answer'));

  if (!isRefusal) {
    return null;
  }

  for (const rule of RESTRICTED_TOPICS) {
    if (rule.pattern.test(question) && !userRoles.includes(rule.requiredRole)) {
      return {
        restricted: true,
        requiredRole: rule.requiredRole,
        documentScope: rule.documentScope,
        reason: `Restricted — requires the ${rule.requiredRole} role (withheld inside SQL retrieval before generation).`,
      };
    }
  }
  return null;
}
