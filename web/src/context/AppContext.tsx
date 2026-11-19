import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react';
import {
  ApiError,
  fetchHealth,
  fetchPublicConfig,
  type PublicConfig,
} from '../lib/api';
import {
  getStoredDemoPassphrase,
  getStoredPersonaKey,
  signInAsPersona,
  signOutSession,
  type AuthMode,
  type SessionState,
} from '../lib/auth';
import { getPersona, type PersonaKey } from '../lib/personas';

export type ServerStatus = 'waking' | 'ready' | 'unreachable';

export interface AppContextValue {
  config: PublicConfig | null;
  serverStatus: ServerStatus;
  wakeElapsedS: number;
  wakeAttempts: number;
  retryWake: () => void;
  session: SessionState;
  signingIn: boolean;
  quotaError: { message: string; retryAfter: string | null } | null;
  setQuotaError: (err: { message: string; retryAfter: string | null } | null) => void;
  selectPersona: (key: PersonaKey, passphrase?: string) => Promise<boolean>;
  signOut: () => Promise<void>;
}

const AppContext = createContext<AppContextValue | null>(null);

export function AppProvider({ children }: { children: ReactNode }) {
  const [config, setConfig] = useState<PublicConfig | null>(null);
  const [serverStatus, setServerStatus] = useState<ServerStatus>('waking');
  const [wakeElapsedS, setWakeElapsedS] = useState(0);
  const [wakeAttempts, setWakeAttempts] = useState(0);
  const [wakeEpoch, setWakeEpoch] = useState(0);
  const [signingIn, setSigningIn] = useState(false);
  const [quotaError, setQuotaError] = useState<{ message: string; retryAfter: string | null } | null>(null);

  const [session, setSession] = useState<SessionState>({
    signedIn: false,
    mode: 'dev_header',
    persona: null,
    accessToken: null,
    error: null,
  });

  // Cold-start health wake loop (Render free tier can take ~60s to start)
  useEffect(() => {
    let cancelled = false;
    const startedAt = Date.now();
    let timerId: number | undefined;

    setServerStatus('waking');
    setWakeElapsedS(0);
    setWakeAttempts(0);

    const tickId = window.setInterval(() => {
      if (!cancelled) {
        setWakeElapsedS(Math.floor((Date.now() - startedAt) / 1000));
      }
    }, 1000);

    const probe = async (attempt: number) => {
      if (cancelled) return;
      setWakeAttempts(attempt);
      const ctrl = new AbortController();
      const timeout = window.setTimeout(() => ctrl.abort(), 8000);
      try {
        const ok = await fetchHealth(ctrl.signal);
        window.clearTimeout(timeout);
        if (!ok) throw new Error('healthz not ok');
        const cfg = await fetchPublicConfig();
        if (cancelled) return;
        setConfig(cfg);
        setServerStatus('ready');
        if (tickId !== undefined) window.clearInterval(tickId);

        // Restore stored persona automatically in dev_header mode or when passphrase is available
        const saved = getStoredPersonaKey();
        if (saved && (cfg.auth_mode === 'dev_header' || getStoredDemoPassphrase())) {
          const next = await signInAsPersona(saved, cfg.auth_mode);
          if (!cancelled) setSession(next);
        } else {
          setSession((prev) => ({ ...prev, mode: cfg.auth_mode }));
        }
      } catch {
        window.clearTimeout(timeout);
        if (cancelled) return;
        const elapsed = (Date.now() - startedAt) / 1000;
        if (elapsed >= 75 || attempt >= 16) {
          setServerStatus('unreachable');
          if (tickId !== undefined) window.clearInterval(tickId);
          return;
        }
        const delayMs = Math.min(5000, 1500 + attempt * 500);
        timerId = window.setTimeout(() => {
          void probe(attempt + 1);
        }, delayMs);
      }
    };

    void probe(1);

    return () => {
      cancelled = true;
      if (timerId !== undefined) window.clearTimeout(timerId);
      if (tickId !== undefined) window.clearInterval(tickId);
    };
  }, [wakeEpoch]);

  const retryWake = useCallback(() => {
    setWakeEpoch((n) => n + 1);
  }, []);

  const selectPersona = useCallback(
    async (key: PersonaKey, passphrase?: string): Promise<boolean> => {
      const mode: AuthMode = config?.auth_mode ?? 'dev_header';
      setSigningIn(true);
      setQuotaError(null);
      try {
        const next = await signInAsPersona(key, mode, passphrase);
        setSession(next);
        return next.signedIn;
      } catch (err) {
        const msg = err instanceof ApiError ? err.message : 'Unable to sign in.';
        setSession({
          signedIn: false,
          mode,
          persona: getPersona(key),
          accessToken: null,
          error: msg,
        });
        return false;
      } finally {
        setSigningIn(false);
      }
    },
    [config],
  );

  const signOut = useCallback(async () => {
    const mode: AuthMode = config?.auth_mode ?? session.mode;
    const next = await signOutSession(mode);
    setSession(next);
    setQuotaError(null);
  }, [config, session.mode]);

  return (
    <AppContext.Provider
      value={{
        config,
        serverStatus,
        wakeElapsedS,
        wakeAttempts,
        retryWake,
        session,
        signingIn,
        quotaError,
        setQuotaError,
        selectPersona,
        signOut,
      }}
    >
      {children}
    </AppContext.Provider>
  );
}

export function useApp(): AppContextValue {
  const ctx = useContext(AppContext);
  if (!ctx) throw new Error('useApp must be used inside AppProvider');
  return ctx;
}
