CREATE TABLE IF NOT EXISTS smartscan_feedback (
    feedback_id BIGSERIAL PRIMARY KEY,
    shop_id BIGINT NOT NULL REFERENCES shops(shop_id),
    barcode TEXT,
    ocr_text_snippet TEXT,
    suggested_category TEXT,
    suggested_brand TEXT,
    suggested_product TEXT,
    corrected_category TEXT,
    corrected_brand TEXT,
    corrected_product TEXT,
    is_correct BOOLEAN NOT NULL DEFAULT TRUE,
    confidence_tier TEXT NOT NULL CHECK (confidence_tier IN ('HIGH', 'MEDIUM', 'LOW')),
    detection_method TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_smartscan_feedback_shop ON smartscan_feedback(shop_id, created_at);
