-- Run as the schema owner, separately from the API process.
CREATE SCHEMA IF NOT EXISTS app;

CREATE TABLE IF NOT EXISTS app.users (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    username varchar(128) UNIQUE NOT NULL CHECK (length(username) > 0),
    display_name text NOT NULL CHECK (length(display_name) > 0),
    password_hash text NOT NULL CHECK (password_hash LIKE '$argon2id$%'),
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS app.sessions (
    token_hash bytea PRIMARY KEY CHECK (octet_length(token_hash) = 32),
    user_id uuid NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
    csrf_token text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    idle_until timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_by_user ON app.sessions(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS sessions_expiry ON app.sessions(LEAST(expires_at, idle_until));

-- Invalidate existing sessions even if an account is later re-enabled.
CREATE OR REPLACE FUNCTION app.invalidate_sessions() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM app.sessions WHERE user_id = OLD.id;
    RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER revoke_on_account_change
AFTER UPDATE OF password_hash, is_active ON app.users
FOR EACH ROW WHEN (OLD.password_hash IS DISTINCT FROM NEW.password_hash
                   OR OLD.is_active IS DISTINCT FROM NEW.is_active)
EXECUTE FUNCTION app.invalidate_sessions();

CREATE TABLE IF NOT EXISTS app.login_attempts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    username_hash bytea NOT NULL,
    peer_hash bytea NOT NULL,
    expires_at timestamptz NOT NULL
);
