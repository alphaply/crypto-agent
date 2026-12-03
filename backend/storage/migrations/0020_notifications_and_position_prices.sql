-- Add average entry/exit price and spot remaining cost overrides, plus order fill notification delivery log.
ALTER TABLE position_history_overrides
    ADD COLUMN IF NOT EXISTS avg_entry_price DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS avg_exit_price DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS remaining_cost DOUBLE PRECISION;

CREATE TABLE IF NOT EXISTS notification_deliveries (
    delivery_key TEXT PRIMARY KEY,
    config_id TEXT,
    channel TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notification_deliveries_created_at
    ON notification_deliveries(created_at);
