import type { SupabaseClient } from '@supabase/supabase-js';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  buildAuthHeaders,
  setStoredDemoPassphrase,
  signInAsPersona,
  signOutSession,
} from './auth';

describe('persona switching and auth headers', () => {
  beforeEach(() => {
    window.sessionStorage.clear();
  });

  it('switches personas immediately in dev_header mode and builds identity headers', async () => {
    const s1 = await signInAsPersona('employee', 'dev_header');
    expect(s1.signedIn).toBe(true);
    expect(s1.persona?.key).toBe('employee');
    expect(buildAuthHeaders(s1)).toEqual({
      'X-Tenant-Id': 'acme',
      'X-User-Id': 'alice',
      'X-Roles': 'employee',
    });

    const s2 = await signInAsPersona('exec', 'dev_header');
    expect(s2.persona?.roles).toContain('exec');
    expect(buildAuthHeaders(s2)['X-Roles']).toBe('employee,exec');

    const out = await signOutSession('dev_header');
    expect(out.signedIn).toBe(false);
    expect(out.persona).toBeNull();
  });

  it('authenticates via Supabase OIDC client and emits Bearer Authorization header', async () => {
    const signInWithPassword = vi.fn().mockResolvedValue({
      data: { session: { access_token: 'jwt-token-xyz' } },
      error: null,
    });
    const signOut = vi.fn().mockResolvedValue({ error: null });
    const fakeClient = { auth: { signInWithPassword, signOut } } as unknown as SupabaseClient;

    // Without passphrase, fails cleanly
    setStoredDemoPassphrase('');
    const missing = await signInAsPersona('it-agent', 'oidc', undefined, fakeClient);
    expect(missing.signedIn).toBe(false);
    expect(missing.error).toContain('passphrase');

    // With passphrase, signs in and stores Bearer token
    const ok = await signInAsPersona('it-agent', 'oidc', 'demo-pass', fakeClient);
    expect(ok.signedIn).toBe(true);
    expect(signInWithPassword).toHaveBeenCalledWith({
      email: 'it-agent@demo.policycopilot.local',
      password: 'demo-pass',
    });
    expect(buildAuthHeaders(ok)).toEqual({ Authorization: 'Bearer jwt-token-xyz' });

    const out = await signOutSession('oidc', fakeClient);
    expect(signOut).toHaveBeenCalled();
    expect(out.signedIn).toBe(false);
  });
});
