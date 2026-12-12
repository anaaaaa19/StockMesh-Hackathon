ALTER TABLE shops
    ADD COLUMN IF NOT EXISTS owner_name TEXT;
ALTER TABLE shops
    ADD COLUMN IF NOT EXISTS contact_phone TEXT;

CREATE TABLE IF NOT EXISTS shop_sessions (
    session_id BIGSERIAL PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    shop_id BIGINT NOT NULL REFERENCES shops(shop_id),
    api_key_id BIGINT REFERENCES shop_api_keys(api_key_id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ix_shop_sessions_shop ON shop_sessions(shop_id, revoked_at);
