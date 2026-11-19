import { createClient, type SupabaseClient } from '@supabase/supabase-js';
import { DEMO_TENANT, getPersona, type Persona, type PersonaKey } from './personas';

export type AuthMode = 'dev_header' | 'oidc';

export interface SessionState {
  signedIn: boolean;
  mode: AuthMode;
  persona: Persona | null;
  accessToken: string | null;
  error: string | null;
}

const PASS_STORAGE_KEY = 'pcp_demo_passphrase';
const PERSONA_STORAGE_KEY = 'pcp_persona_key';

let cachedSupabase: SupabaseClient | null = null;

export function getSupabaseClient(): SupabaseClient | null {
  const url = import.meta.env.VITE_SUPABASE_URL as string | undefined;
  const anonKey = import.meta.env.VITE_SUPABASE_ANON_KEY as string | undefined;
  if (!url || !anonKey) {
    return null;
  }
  if (!cachedSupabase) {
    cachedSupabase = createClient(url, anonKey, {
      auth: {
        persistSession: true,
        autoRefreshToken: true,
      },
    });
  }
  return cachedSupabase;
}

export function getStoredDemoPassphrase(): string {
  const fromEnv = (import.meta.env.VITE_DEMO_PASSWORD as string | undefined) ?? '';
  if (fromEnv) return fromEnv;
  try {
    return window.sessionStorage.getItem(PASS_STORAGE_KEY) ?? '';
  } catch {
    return '';
  }
}

export function setStoredDemoPassphrase(passphrase: string): void {
  try {
    if (passphrase) {
      window.sessionStorage.setItem(PASS_STORAGE_KEY, passphrase);
    } else {
      window.sessionStorage.removeItem(PASS_STORAGE_KEY);
    }
  } catch {
    // ignore storage errors in private contexts
  }
}

export function getStoredPersonaKey(): PersonaKey | null {
  try {
    const raw = window.sessionStorage.getItem(PERSONA_STORAGE_KEY);
    if (raw === 'employee' || raw === 'it-agent' || raw === 'it-admin' || raw === 'exec') {
      return raw;
    }
  } catch {
    // ignore
  }
  return null;
}

export function setStoredPersonaKey(key: PersonaKey | null): void {
  try {
    if (key) {
      window.sessionStorage.setItem(PERSONA_STORAGE_KEY, key);
    } else {
      window.sessionStorage.removeItem(PERSONA_STORAGE_KEY);
    }
  } catch {
    // ignore
  }
}

export function buildAuthHeaders(session: SessionState, overridePersona?: Persona): Record<string, string> {
  const target = overridePersona ?? session.persona;
  if (!target) {
    return {};
  }
  if (session.mode === 'oidc' && session.accessToken && !overridePersona) {
    return {
      Authorization: `Bearer ${session.accessToken}`,
    };
  }
  return {
    'X-Tenant-Id': DEMO_TENANT,
    'X-User-Id': target.userId,
    'X-Roles': target.roles.join(','),
  };
}

export async function signInAsPersona(
  key: PersonaKey,
  mode: AuthMode,
  passphrase?: string,
  supabaseClient?: SupabaseClient | null,
): Promise<SessionState> {
  const persona = getPersona(key);
  if (mode === 'dev_header') {
    setStoredPersonaKey(key);
    return {
      signedIn: true,
      mode: 'dev_header',
      persona,
      accessToken: null,
      error: null,
    };
  }

  const client = supabaseClient !== undefined ? supabaseClient : getSupabaseClient();
  if (!client) {
    return {
      signedIn: false,
      mode: 'oidc',
      persona: null,
      accessToken: null,
      error: 'Supabase environment variables (VITE_SUPABASE_URL, VITE_SUPABASE_ANON_KEY) are not configured.',
    };
  }

  const pw = passphrase ?? getStoredDemoPassphrase();
  if (!pw) {
    return {
      signedIn: false,
      mode: 'oidc',
      persona: null,
      accessToken: null,
      error: 'Enter the demo sandbox passphrase once to sign in as this persona.',
    };
  }

  const { data, error } = await client.auth.signInWithPassword({
    email: persona.email,
    password: pw,
  });
  if (error || !data.session?.access_token) {
    return {
      signedIn: false,
      mode: 'oidc',
      persona: null,
      accessToken: null,
      error: error?.message ?? 'Sign-in did not return an access token.',
    };
  }

  if (passphrase) {
    setStoredDemoPassphrase(passphrase);
  }
  setStoredPersonaKey(key);
  return {
    signedIn: true,
    mode: 'oidc',
    persona,
    accessToken: data.session.access_token,
    error: null,
  };
}

export async function signOutSession(mode: AuthMode, supabaseClient?: SupabaseClient | null): Promise<SessionState> {
  setStoredPersonaKey(null);
  if (mode === 'oidc') {
    const client = supabaseClient !== undefined ? supabaseClient : getSupabaseClient();
    if (client) {
      await client.auth.signOut();
    }
  }
  return {
    signedIn: false,
    mode,
    persona: null,
    accessToken: null,
    error: null,
  };
}
