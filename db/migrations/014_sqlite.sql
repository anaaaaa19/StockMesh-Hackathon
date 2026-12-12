CREATE TABLE IF NOT EXISTS adaption_datasets (
    local_dataset_id INTEGER PRIMARY KEY,
    shop_id INTEGER REFERENCES shops(shop_id),
    dataset_name TEXT NOT NULL,
    version_tag TEXT NOT NULL,
    file_path TEXT NOT NULL,
    adapted_file_path TEXT,
    row_count INTEGER NOT NULL,
    quality_summary_json TEXT NOT NULL,
    adaption_dataset_id TEXT,
    adapt_run_id TEXT,
    upload_status TEXT NOT NULL DEFAULT 'prepared',
    adapt_status TEXT NOT NULL DEFAULT 'not_started',
    estimated_credits REAL,
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS adaption_experiments (
    local_experiment_id INTEGER PRIMARY KEY,
    local_dataset_id INTEGER REFERENCES adaption_datasets(local_dataset_id),
    adaption_dataset_id TEXT NOT NULL,
    experiment_id TEXT,
    experiment_name TEXT NOT NULL,
    objective TEXT NOT NULL,
    model_id TEXT,
    training_method TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    best_win_rate REAL,
    metrics_json TEXT,
    baseline_comparison_json TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS adaption_jobs (
    job_id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    shop_id INTEGER,
    status TEXT NOT NULL DEFAULT 'queued',
    result_json TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS adaption_state (
    state_key TEXT PRIMARY KEY,
    state_json TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_adaption_datasets_shop ON adaption_datasets(shop_id, created_at);
CREATE INDEX IF NOT EXISTS ix_adaption_experiments_dataset ON adaption_experiments(local_dataset_id, created_at);
