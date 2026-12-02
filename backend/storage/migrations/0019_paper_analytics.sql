-- Paper call-volume telemetry and symbol/notional analytics extensions.
CREATE TABLE paper_tool_calls (
    id BIGSERIAL PRIMARY KEY,
    timestamp DOUBLE PRECISION NOT NULL,
    namespace TEXT NOT NULL,
    principal TEXT NOT NULL,
    user_id TEXT,
    tool TEXT NOT NULL,
    status TEXT NOT NULL,
    duration_ms DOUBLE PRECISION,
    error TEXT
);
CREATE INDEX idx_paper_tool_calls_scope_time ON paper_tool_calls(namespace, timestamp DESC);
CREATE INDEX idx_paper_tool_calls_tool ON paper_tool_calls(namespace, tool, timestamp DESC);

ALTER TABLE paper_statistics_events
    ADD COLUMN IF NOT EXISTS symbol TEXT,
    ADD COLUMN IF NOT EXISTS market_type TEXT,
    ADD COLUMN IF NOT EXISTS action TEXT,
    ADD COLUMN IF NOT EXISTS notional NUMERIC;
CREATE INDEX IF NOT EXISTS idx_paper_statistics_events_symbol
    ON paper_statistics_events(namespace, symbol, timestamp);

ALTER TABLE paper_statistics_cycles
    ADD COLUMN IF NOT EXISTS symbol TEXT,
    ADD COLUMN IF NOT EXISTS market_type TEXT;
CREATE INDEX IF NOT EXISTS idx_paper_statistics_cycles_symbol
    ON paper_statistics_cycles(namespace, symbol, closed_at);

-- Backfill existing projected events from authoritative paper_events.
UPDATE paper_statistics_events se
SET
    symbol = COALESCE(
        se.symbol,
        NULLIF(e.payload::jsonb->'fill'->>'symbol', ''),
        NULLIF(e.payload::jsonb->>'symbol', '')
    ),
    market_type = COALESCE(
        se.market_type,
        NULLIF(e.payload::jsonb->'fill'->>'market_type', ''),
        CASE WHEN e.kind = 'liquidation' THEN 'swap' ELSE NULL END
    ),
    action = COALESCE(
        se.action,
        NULLIF(e.payload::jsonb->'fill'->>'action', ''),
        CASE WHEN e.kind = 'liquidation' THEN 'liquidation' ELSE se.kind END
    ),
    notional = COALESCE(
        se.notional,
        CASE
            WHEN NULLIF(e.payload::jsonb->'fill'->>'notional', '') IS NOT NULL
                THEN (e.payload::jsonb->'fill'->>'notional')::numeric
            WHEN NULLIF(e.payload::jsonb->'fill'->>'price', '') IS NOT NULL
                 AND NULLIF(e.payload::jsonb->'fill'->>'amount', '') IS NOT NULL
                THEN ABS((e.payload::jsonb->'fill'->>'price')::numeric * (e.payload::jsonb->'fill'->>'amount')::numeric)
            WHEN e.kind = 'liquidation'
                 AND NULLIF(e.payload::jsonb->>'price', '') IS NOT NULL
                 AND NULLIF(e.payload::jsonb->>'amount', '') IS NOT NULL
                THEN ABS((e.payload::jsonb->>'price')::numeric * (e.payload::jsonb->>'amount')::numeric)
            ELSE NULL
        END
    )
FROM paper_events e
WHERE se.event_id = e.id
  AND (se.is_fill OR se.is_liquidation);

UPDATE paper_statistics_cycles sc
SET
    symbol = COALESCE(
        sc.symbol,
        NULLIF(e.payload::jsonb->'fill'->>'symbol', ''),
        NULLIF(e.payload::jsonb->>'symbol', '')
    ),
    market_type = COALESCE(
        sc.market_type,
        NULLIF(e.payload::jsonb->'fill'->>'market_type', ''),
        CASE WHEN e.kind = 'liquidation' THEN 'swap' ELSE NULL END
    )
FROM paper_events e
WHERE sc.first_event_id = e.id
  AND (sc.symbol IS NULL OR sc.market_type IS NULL);
