CREATE TABLE IF NOT EXISTS dashboard_position_observations (
    config_id text,symbol text,mode text NOT NULL,config_revision text NOT NULL,
    observed_at double precision NOT NULL,complete boolean NOT NULL,
    positions jsonb NOT NULL,PRIMARY KEY(config_id,symbol)
);
CREATE OR REPLACE FUNCTION clear_dashboard_positions() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM dashboard_position_observations WHERE config_id=OLD.config_id;
    RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS clear_position_cache ON agent_configs;
CREATE TRIGGER clear_position_cache AFTER DELETE ON agent_configs
    FOR EACH ROW EXECUTE FUNCTION clear_dashboard_positions();
