/**
 * Role-based redaction bar logic.
 * Detects when a user without the required role asks about a restricted policy topic and
 * receives no citations from that restricted folder (either an I-don't-know refusal or only
 * unrelated general docs).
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
  sourcePrefix: string;
  documentScope: string;
}

const RESTRICTED_TOPICS: readonly RestrictedTopicRule[] = [
  {
    pattern:
      /\b(exec(utive)?|board|severance|bonus\s+pool|acquisition|m&a|project\s+lighthouse|reorg(anization)?|compensation\s+band|e5\s+to\s+e7|salary\s+bands?)\b/i,
    requiredRole: 'exec',
    sourcePrefix: 'exec/',
    documentScope: 'Executive policy & reorganization documents',
  },
  {
    pattern: /\b(budget\s+approval|finance\s+audit|quarterly\s+budget)\b/i,
    requiredRole: 'finance',
    sourcePrefix: 'finance/',
    documentScope: 'Finance-restricted budget documents',
  },
];

export function evaluateRedaction(params: {
  question: string;
  answerText: string;
  citationsCount: number;
  citationSources?: readonly string[];
  userRoles: readonly string[];
}): RedactionNotice | null {
  const { question, answerText, citationsCount, citationSources = [], userRoles } = params;
  const isGuardrailBlock = answerText.toLowerCase().includes("can't help with that request");
  if (isGuardrailBlock) {
    return null;
  }

  for (const rule of RESTRICTED_TOPICS) {
    if (!rule.pattern.test(question)) {
      continue;
    }
    if (userRoles.includes(rule.requiredRole)) {
      return null;
    }
    const sawRestrictedDoc = citationSources.some((src) => src.startsWith(rule.sourcePrefix));
    const isRefusal =
      citationsCount === 0 ||
      answerText.toLowerCase().includes("don't have enough information") ||
      !sawRestrictedDoc;

    if (isRefusal) {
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
