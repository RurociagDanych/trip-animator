DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'grafana_cost_ro') THEN
    EXECUTE format('CREATE ROLE grafana_cost_ro LOGIN PASSWORD %L', current_setting('trip.grafana_cost_password'));
  ELSE
    EXECUTE format('ALTER ROLE grafana_cost_ro WITH LOGIN PASSWORD %L', current_setting('trip.grafana_cost_password'));
  END IF;
END
$$;

REVOKE ALL ON SCHEMA public FROM grafana_cost_ro;
GRANT USAGE ON SCHEMA public TO grafana_cost_ro;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM grafana_cost_ro;
GRANT SELECT ON TABLE usage_cost_events TO grafana_cost_ro;
GRANT SELECT ON TABLE v_project_cost_summary TO grafana_cost_ro;
GRANT SELECT ON TABLE v_render_cost_with_project_weather TO grafana_cost_ro;
