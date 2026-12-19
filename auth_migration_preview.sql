BEGIN;

-- Running upgrade acb42c6acc37 -> b35a0201c001

CREATE TABLE users (
    id UUID NOT NULL, 
    email VARCHAR(254) NOT NULL, 
    full_name VARCHAR(150) NOT NULL, 
    password_hash TEXT NOT NULL, 
    role VARCHAR(20) DEFAULT 'user' NOT NULL, 
    is_active BOOLEAN DEFAULT true NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT uq_users_email UNIQUE (email), 
    CONSTRAINT ck_users_email_normalized CHECK (length(email) > 0 AND email = lower(trim(email))), 
    CONSTRAINT ck_users_full_name_not_empty CHECK (length(trim(full_name)) > 0), 
    CONSTRAINT ck_users_password_hash_not_empty CHECK (length(trim(password_hash)) > 0), 
    CONSTRAINT ck_users_role CHECK (role IN ('user', 'admin'))
);

CREATE TABLE auth_sessions (
    id UUID NOT NULL, 
    user_id UUID NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    last_used_at TIMESTAMP WITH TIME ZONE, 
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    revoked_at TIMESTAMP WITH TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE RESTRICT, 
    CONSTRAINT ck_auth_sessions_expiry CHECK (expires_at > created_at), 
    CONSTRAINT ck_auth_sessions_last_used CHECK (last_used_at IS NULL OR last_used_at >= created_at), 
    CONSTRAINT ck_auth_sessions_revoked CHECK (revoked_at IS NULL OR revoked_at >= created_at)
);

CREATE INDEX ix_auth_sessions_user_id ON auth_sessions (user_id);

CREATE INDEX ix_auth_sessions_expires_at ON auth_sessions (expires_at);

CREATE TABLE refresh_tokens (
    id UUID NOT NULL, 
    session_id UUID NOT NULL, 
    token_hash VARCHAR(64) NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    used_at TIMESTAMP WITH TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(session_id) REFERENCES auth_sessions (id) ON DELETE CASCADE, 
    CONSTRAINT uq_refresh_tokens_token_hash UNIQUE (token_hash), 
    CONSTRAINT ck_refresh_tokens_hash_format CHECK (token_hash ~ '^[0-9a-f]{64}$'), 
    CONSTRAINT ck_refresh_tokens_expiry CHECK (expires_at > created_at), 
    CONSTRAINT ck_refresh_tokens_used_at CHECK (used_at IS NULL OR (used_at >= created_at AND used_at < expires_at))
);

CREATE INDEX ix_refresh_tokens_session_id ON refresh_tokens (session_id);

CREATE UNIQUE INDEX uq_refresh_tokens_unconsumed_session ON refresh_tokens (session_id) WHERE used_at IS NULL;

UPDATE alembic_version SET version_num='b35a0201c001' WHERE alembic_version.version_num = 'acb42c6acc37';

COMMIT;

