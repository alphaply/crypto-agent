CREATE TABLE IF NOT EXISTS paper_active_instruments (
    namespace text, user_id text, market_type text, symbol text,
    storage_id bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    PRIMARY KEY(namespace,user_id,market_type,symbol)
);
CREATE INDEX IF NOT EXISTS paper_instrument_targets ON paper_active_instruments(market_type,symbol,storage_id);
CREATE TABLE IF NOT EXISTS paper_account_work (
    namespace text, user_id text, kind text, due_at double precision NOT NULL DEFAULT 0,
    revision bigint NOT NULL DEFAULT 1, cursor bigint NOT NULL DEFAULT 0,
    progress jsonb NOT NULL DEFAULT '{}', PRIMARY KEY(namespace,user_id,kind)
);
CREATE INDEX IF NOT EXISTS paper_due ON paper_account_work(kind,due_at,namespace,user_id);
ALTER TABLE paper_resource_origins ADD COLUMN IF NOT EXISTS source_revision bigint;
CREATE INDEX IF NOT EXISTS paper_live_watch ON paper_receipt_watch(storage_id) WHERE active=1;
CREATE INDEX IF NOT EXISTS paper_live_orders ON paper_orders(namespace,user_id,created_at,order_id) WHERE state='open';
CREATE INDEX IF NOT EXISTS paper_bad_performance ON paper_performance_events(namespace,user_id,event_id) WHERE state!='binance';

CREATE OR REPLACE FUNCTION paper_invalidate() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    ns text := coalesce(NEW.namespace,OLD.namespace);
    uid text := coalesce(NEW.user_id,OLD.user_id);
    jobs text[];
BEGIN
    IF TG_TABLE_NAME='paper_accounts' AND TG_OP='DELETE' THEN
        DELETE FROM paper_active_instruments WHERE namespace=ns AND user_id=uid;
        DELETE FROM paper_account_work WHERE namespace=ns AND user_id=uid;
        RETURN NULL;
    END IF;
    IF TG_TABLE_NAME='paper_operations' AND TG_OP='INSERT' THEN
        IF (CASE WHEN NEW.result IS JSON OBJECT THEN
            NEW.result::jsonb ?| ARRAY['order','orders','protection_orders'] ELSE false END) THEN
            INSERT INTO paper_receipt_watch(namespace,user_id,operation_id,active)
            VALUES(ns,uid,NEW.operation_id,1) ON CONFLICT DO NOTHING;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM paper_origin_scans WHERE namespace=ns AND user_id=uid) THEN
            RETURN NULL;
        END IF;
    END IF;
    jobs := CASE TG_TABLE_NAME
        WHEN 'paper_accounts' THEN ARRAY['upgrade','statistics']
        WHEN 'paper_events' THEN ARRAY['performance','statistics']
        WHEN 'paper_orders' THEN ARRAY['instruments','origin']
        ELSE ARRAY['origin','instruments','performance'] END;
    INSERT INTO paper_account_work(namespace,user_id,kind,progress)
    SELECT ns,uid,unnest(jobs),CASE WHEN TG_TABLE_NAME='paper_events' AND TG_OP<>'INSERT'
        THEN '{"rebuild":true}'::jsonb ELSE '{}'::jsonb END
    ON CONFLICT(namespace,user_id,kind) DO UPDATE SET due_at=0, revision=paper_account_work.revision+1,
        cursor=0,progress=CASE WHEN paper_account_work.progress ? 'rebuild'
                      THEN '{"rebuild":true}'::jsonb ELSE excluded.progress END;
    IF TG_TABLE_NAME='paper_events' AND TG_OP<>'INSERT' THEN
        UPDATE paper_statistics_accounts SET complete=false WHERE namespace=ns AND user_id=uid AND complete;
    END IF;
    RETURN NULL;
END $$;
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['paper_accounts','paper_orders','paper_events','paper_operations'] LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS paper_dirty ON %I',t);
        EXECUTE format('CREATE TRIGGER paper_dirty AFTER INSERT OR UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION paper_invalidate()',t);
    END LOOP;
END $$;
INSERT INTO paper_account_work(namespace,user_id,kind)
SELECT namespace,user_id,'upgrade' FROM paper_accounts ON CONFLICT DO NOTHING;
