-- Migration 0002: Supabase Auth profiles table and Custom Access Token Hook.
--
-- Security model:
-- 1. `public.profiles` stores each user's authoritative `tenant_id`, `roles`, and `is_probe` flag.
--    Users can NEVER read or edit this table via Supabase Data API (`anon`/`authenticated` revoked;
--    RLS forced with no permissive policies for client roles).
-- 2. `public.custom_access_token_hook(event jsonb)` runs inside Supabase Auth (`supabase_auth_admin`)
--    when issuing an access token and injects `tenant_id`, `roles`, and `is_probe` into the JWT
--    claims (both top-level and under `app_metadata`). If no profile row exists, the hook omits
--    `tenant_id` and `roles`, so the FastAPI OidcAuthenticator fails closed with HTTP 401.
-- 3. Asymmetric JWT signing keys (ES256 or RS256) MUST be enabled in Supabase Dashboard:
--    Authentication -> Settings -> JWT Keys (legacy HS256 shared-secret tokens are rejected by design).
-- 4. Enable this hook in Supabase Dashboard:
--    Authentication -> Hooks -> Customize Access Token (JWT) Claims -> public.custom_access_token_hook.
--
-- # VERIFY: execution of custom_access_token_hook against live Supabase Auth is UNVERIFIED locally.

CREATE TABLE IF NOT EXISTS public.profiles (
    user_id UUID PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL,
    roles TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
    display_name VARCHAR(128) NOT NULL DEFAULT '',
    is_probe BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

-- Link to Supabase auth.users when running inside a Supabase project.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.tables
        WHERE table_schema = 'auth' AND table_name = 'users'
    ) AND NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'profiles_user_id_fkey'
    ) THEN
        ALTER TABLE public.profiles
            ADD CONSTRAINT profiles_user_id_fkey
            FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;
    END IF;
END $$;

ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.profiles FORCE ROW LEVEL SECURITY;

-- Lock down profiles from Supabase Data API client roles; grant read-only access to auth admin.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL PRIVILEGES ON TABLE public.profiles FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL PRIVILEGES ON TABLE public.profiles FROM authenticated;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'supabase_auth_admin') THEN
        GRANT USAGE ON SCHEMA public TO supabase_auth_admin;
        GRANT SELECT ON TABLE public.profiles TO supabase_auth_admin;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN
        GRANT USAGE ON SCHEMA public TO service_role;
        GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.profiles TO service_role;
    END IF;
END $$;

CREATE OR REPLACE FUNCTION public.custom_access_token_hook(event JSONB)
RETURNS JSONB
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    claims JSONB;
    app_meta JSONB;
    profile_row RECORD;
BEGIN
    claims := COALESCE(event->'claims', '{}'::JSONB);

    SELECT tenant_id, roles, is_probe
    INTO profile_row
    FROM public.profiles
    WHERE user_id = (event->>'user_id')::UUID;

    IF FOUND THEN
        app_meta := COALESCE(claims->'app_metadata', '{}'::JSONB);
        app_meta := jsonb_set(app_meta, '{tenant_id}', to_jsonb(profile_row.tenant_id), TRUE);
        app_meta := jsonb_set(app_meta, '{roles}', to_jsonb(profile_row.roles), TRUE);
        app_meta := jsonb_set(app_meta, '{is_probe}', to_jsonb(profile_row.is_probe), TRUE);

        claims := jsonb_set(claims, '{app_metadata}', app_meta, TRUE);
        claims := jsonb_set(claims, '{tenant_id}', to_jsonb(profile_row.tenant_id), TRUE);
        claims := jsonb_set(claims, '{roles}', to_jsonb(profile_row.roles), TRUE);
        claims := jsonb_set(claims, '{is_probe}', to_jsonb(profile_row.is_probe), TRUE);
        event := jsonb_set(event, '{claims}', claims, TRUE);
    END IF;

    RETURN event;
END;
$$;

REVOKE ALL ON FUNCTION public.custom_access_token_hook(JSONB) FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE EXECUTE ON FUNCTION public.custom_access_token_hook(JSONB) FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE EXECUTE ON FUNCTION public.custom_access_token_hook(JSONB) FROM authenticated;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'supabase_auth_admin') THEN
        GRANT EXECUTE ON FUNCTION public.custom_access_token_hook(JSONB) TO supabase_auth_admin;
    END IF;
END $$;
