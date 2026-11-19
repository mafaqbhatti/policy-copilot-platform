export type PersonaKey = 'employee' | 'it-agent' | 'it-admin' | 'exec';

export interface Persona {
  key: PersonaKey;
  userId: string;
  email: string;
  name: string;
  title: string;
  roles: string[];
  summary: string;
  canApproveClose: boolean;
  canApproveDelete: boolean;
  canReadAudit: boolean;
  canSeeExecDocs: boolean;
}

export const DEMO_TENANT = 'acme';

export const PERSONAS: readonly Persona[] = [
  {
    key: 'employee',
    userId: 'alice',
    email: 'employee@demo.policycopilot.local',
    name: 'Alice Chen',
    title: 'Employee',
    roles: ['employee'],
    summary: 'Reads general HR/IT policies and opens or requests ticket closure (needs approval).',
    canApproveClose: false,
    canApproveDelete: false,
    canReadAudit: false,
    canSeeExecDocs: false,
  },
  {
    key: 'it-agent',
    userId: 'ivy',
    email: 'it-agent@demo.policycopilot.local',
    name: 'Ivy Patel',
    title: 'IT Agent',
    roles: ['employee', 'it-agent'],
    summary: 'Reviews and approves ticket-close requests; cannot self-approve own requests.',
    canApproveClose: true,
    canApproveDelete: false,
    canReadAudit: false,
    canSeeExecDocs: false,
  },
  {
    key: 'it-admin',
    userId: 'ada',
    email: 'it-admin@demo.policycopilot.local',
    name: 'Ada Okafor',
    title: 'IT & Tenant Admin',
    roles: ['employee', 'it-agent', 'it-admin', 'tenant-admin'],
    summary: 'Approves ticket deletions, reads the audit trail, and resets the demo tenant.',
    canApproveClose: true,
    canApproveDelete: true,
    canReadAudit: true,
    canSeeExecDocs: false,
  },
  {
    key: 'exec',
    userId: 'erin',
    email: 'exec@demo.policycopilot.local',
    name: 'Erin Sato',
    title: 'Executive',
    roles: ['employee', 'exec'],
    summary: 'Authorized to retrieve executive-only compensation and board policy documents.',
    canApproveClose: false,
    canApproveDelete: false,
    canReadAudit: false,
    canSeeExecDocs: true,
  },
] as const;

export function getPersona(key: PersonaKey): Persona {
  const found = PERSONAS.find((p) => p.key === key);
  return found ?? PERSONAS[0]!;
}
