ALTER TABLE shops
    ADD COLUMN owner_name TEXT;
ALTER TABLE shops
    ADD COLUMN contact_phone TEXT;

CREATE TABLE IF NOT EXISTS shop_sessions (
    session_id INTEGER PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    api_key_id INTEGER REFERENCES shop_api_keys(api_key_id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TEXT NOT NULL,
    revoked_at TEXT
);

CREATE INDEX IF NOT EXISTS ix_shop_sessions_shop ON shop_sessions(shop_id, revoked_at);
