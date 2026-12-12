ALTER TABLE shops
    ADD COLUMN IF NOT EXISTS email TEXT;
ALTER TABLE shops
    ADD COLUMN IF NOT EXISTS address TEXT;
ALTER TABLE shops
    ADD COLUMN IF NOT EXISTS state TEXT;
ALTER TABLE shops
    ADD COLUMN IF NOT EXISTS pincode TEXT;
ALTER TABLE shops
    ADD COLUMN IF NOT EXISTS category TEXT;
ALTER TABLE shops
    ADD COLUMN IF NOT EXISTS is_synthetic BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS shop_suppliers (
    supplier_id BIGSERIAL PRIMARY KEY,
    shop_id BIGINT NOT NULL REFERENCES shops(shop_id),
    name TEXT NOT NULL,
    phone TEXT,
    email TEXT,
    city TEXT,
    lead_time_days INTEGER NOT NULL DEFAULT 2 CHECK (lead_time_days >= 0),
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_shop_suppliers_shop ON shop_suppliers(shop_id, name);
