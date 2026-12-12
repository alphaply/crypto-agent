CREATE TABLE IF NOT EXISTS background_receipt_work (
    source text,owner_id text,operation_id text,scan_id bigint NOT NULL,
    next_attempt double precision NOT NULL DEFAULT 0,revision bigint NOT NULL DEFAULT 1,
    PRIMARY KEY(source,owner_id,operation_id)
);
CREATE INDEX IF NOT EXISTS receipt_due ON background_receipt_work(source,next_attempt,scan_id);
CREATE INDEX IF NOT EXISTS mock_active_orders ON mock_orders(config_id,storage_id) WHERE status='OPEN';
CREATE INDEX IF NOT EXISTS mock_active_positions ON mock_positions(config_id,storage_id) WHERE quantity>0;
CREATE INDEX IF NOT EXISTS mock_active_exits ON mock_exit_orders(config_id,storage_id)
    WHERE status IN ('OPEN','WAITING_TRIGGER','PENDING','UNKNOWN');

CREATE OR REPLACE FUNCTION schedule_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    src text := TG_ARGV[0];
    owner_key text;
BEGIN
    IF src='trade' THEN
        owner_key := coalesce(NEW.config_id,OLD.config_id);
    ELSE
        owner_key := coalesce(NEW.profile_id,OLD.profile_id);
    END IF;
    IF TG_OP='DELETE' THEN
        DELETE FROM background_receipt_work WHERE source=src AND owner_id=owner_key AND operation_id=OLD.operation_id;
    ELSE
        IF TG_OP='UPDATE' AND NEW.result IS NOT DISTINCT FROM OLD.result THEN
            IF src='trade' THEN
                IF NEW.status IS NOT DISTINCT FROM OLD.status THEN RETURN NULL; END IF;
            ELSE
                IF NEW.state IS NOT DISTINCT FROM OLD.state THEN RETURN NULL; END IF;
            END IF;
        END IF;
        INSERT INTO background_receipt_work(source,owner_id,operation_id,scan_id)
        VALUES(src,owner_key,NEW.operation_id,NEW.storage_id)
        ON CONFLICT(source,owner_id,operation_id) DO UPDATE SET
            scan_id=excluded.scan_id,next_attempt=0,revision=background_receipt_work.revision+1;
    END IF;
    RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS receipt_due ON trade_action_runs;
CREATE TRIGGER receipt_due AFTER INSERT OR UPDATE OR DELETE ON trade_action_runs
    FOR EACH ROW EXECUTE FUNCTION schedule_receipt('trade');
DROP TRIGGER IF EXISTS receipt_due ON mcp_operations;
CREATE TRIGGER receipt_due AFTER INSERT OR UPDATE OR DELETE ON mcp_operations
    FOR EACH ROW EXECUTE FUNCTION schedule_receipt('mcp');
