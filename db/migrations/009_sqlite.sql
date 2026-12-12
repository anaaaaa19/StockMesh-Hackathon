ALTER TABLE forecasts
    ADD COLUMN forecast_status TEXT NOT NULL DEFAULT 'BASELINE';
ALTER TABLE forecasts
    ADD COLUMN model_version TEXT;

CREATE TABLE IF NOT EXISTS inventory_lots (
    lot_id INTEGER PRIMARY KEY,
    shop_product_id INTEGER NOT NULL REFERENCES shop_products(shop_product_id),
    lot_code TEXT NOT NULL,
    quantity NUMERIC NOT NULL CHECK (quantity >= 0),
    remaining_quantity NUMERIC NOT NULL CHECK (remaining_quantity >= 0 AND remaining_quantity <= quantity),
    unit_cost NUMERIC NOT NULL CHECK (unit_cost >= 0),
    received_at TEXT NOT NULL,
    expiry_date TEXT,
    is_synthetic INTEGER NOT NULL DEFAULT 0,
    UNIQUE (shop_product_id, lot_code)
);

CREATE INDEX IF NOT EXISTS ix_inventory_lots_product_expiry
    ON inventory_lots(shop_product_id, expiry_date);
