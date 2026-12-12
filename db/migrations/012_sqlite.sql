ALTER TABLE incoming_purchases
    ADD COLUMN supplier_id INTEGER;
ALTER TABLE incoming_purchases
    ADD COLUMN supplier_name TEXT;
ALTER TABLE incoming_purchases
    ADD COLUMN lifecycle_status TEXT;
ALTER TABLE incoming_purchases
    ADD COLUMN delivery_charge NUMERIC NOT NULL DEFAULT 0;
ALTER TABLE incoming_purchases
    ADD COLUMN notes TEXT;
ALTER TABLE incoming_purchases
    ADD COLUMN dispatched_at TEXT;
ALTER TABLE incoming_purchases
    ADD COLUMN received_at TEXT;

CREATE TABLE IF NOT EXISTS shop_vehicles (
    vehicle_id INTEGER PRIMARY KEY,
    shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    name TEXT NOT NULL,
    capacity_units INTEGER NOT NULL DEFAULT 60 CHECK (capacity_units > 0),
    capacity_grams INTEGER NOT NULL DEFAULT 100000 CHECK (capacity_grams > 0),
    capacity_ml INTEGER NOT NULL DEFAULT 100000 CHECK (capacity_ml > 0),
    start_latitude NUMERIC,
    start_longitude NUMERIC,
    start_label TEXT,
    activation_cost_inr NUMERIC NOT NULL DEFAULT 60,
    cost_per_km_inr NUMERIC NOT NULL DEFAULT 12,
    speed_kmph NUMERIC NOT NULL DEFAULT 24,
    max_distance_km NUMERIC NOT NULL DEFAULT 150,
    available INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_shop_vehicles_shop ON shop_vehicles(shop_id, available);

CREATE TABLE IF NOT EXISTS shop_route_plans (
    plan_id TEXT PRIMARY KEY,
    shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'confirmed', 'dispatched')),
    routing_provider TEXT NOT NULL DEFAULT 'haversine',
    objective TEXT NOT NULL DEFAULT 'balanced',
    total_distance_km NUMERIC NOT NULL DEFAULT 0,
    total_duration_min NUMERIC NOT NULL DEFAULT 0,
    estimated_cost_inr NUMERIC NOT NULL DEFAULT 0,
    independent_cost_inr NUMERIC NOT NULL DEFAULT 0,
    independent_distance_km NUMERIC NOT NULL DEFAULT 0,
    independent_vehicles INTEGER NOT NULL DEFAULT 0,
    consolidated_vehicles INTEGER NOT NULL DEFAULT 0,
    savings_inr NUMERIC NOT NULL DEFAULT 0,
    capacity_utilization_pct NUMERIC NOT NULL DEFAULT 0,
    deliveries_count INTEGER NOT NULL DEFAULT 0,
    routes_json TEXT NOT NULL,
    comparison_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    confirmed_at TEXT,
    dispatched_at TEXT
);

CREATE INDEX IF NOT EXISTS ix_shop_route_plans_shop ON shop_route_plans(shop_id, created_at);

CREATE TABLE IF NOT EXISTS rejected_opportunities (
    shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    donor_shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    buyer_shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    canonical_product_id INTEGER NOT NULL REFERENCES canonical_products(canonical_product_id),
    reason TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (shop_id, donor_shop_id, buyer_shop_id, canonical_product_id)
);
