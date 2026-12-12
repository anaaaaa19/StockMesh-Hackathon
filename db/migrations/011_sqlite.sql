ALTER TABLE shops
    ADD COLUMN email TEXT;
ALTER TABLE shops
    ADD COLUMN address TEXT;
ALTER TABLE shops
    ADD COLUMN state TEXT;
ALTER TABLE shops
    ADD COLUMN pincode TEXT;
ALTER TABLE shops
    ADD COLUMN category TEXT;
ALTER TABLE shops
    ADD COLUMN is_synthetic INTEGER NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS shop_suppliers (
    supplier_id INTEGER PRIMARY KEY,
    shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    name TEXT NOT NULL,
    phone TEXT,
    email TEXT,
    city TEXT,
    lead_time_days INTEGER NOT NULL DEFAULT 2 CHECK (lead_time_days >= 0),
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_shop_suppliers_shop ON shop_suppliers(shop_id, name);
