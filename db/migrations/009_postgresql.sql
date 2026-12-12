ALTER TABLE forecasts
    ADD COLUMN IF NOT EXISTS forecast_status TEXT NOT NULL DEFAULT 'BASELINE';
ALTER TABLE forecasts
    ADD COLUMN IF NOT EXISTS model_version TEXT;

CREATE TABLE IF NOT EXISTS inventory_lots (
    lot_id BIGSERIAL PRIMARY KEY,
    shop_product_id BIGINT NOT NULL REFERENCES shop_products(shop_product_id),
    lot_code TEXT NOT NULL,
    quantity NUMERIC(14, 3) NOT NULL CHECK (quantity >= 0),
    remaining_quantity NUMERIC(14, 3) NOT NULL CHECK (remaining_quantity >= 0 AND remaining_quantity <= quantity),
    unit_cost NUMERIC(14, 2) NOT NULL CHECK (unit_cost >= 0),
    received_at TIMESTAMPTZ NOT NULL,
    expiry_date DATE,
    is_synthetic BOOLEAN NOT NULL DEFAULT FALSE,
    UNIQUE (shop_product_id, lot_code)
);

CREATE INDEX IF NOT EXISTS ix_inventory_lots_product_expiry
    ON inventory_lots(shop_product_id, expiry_date);
