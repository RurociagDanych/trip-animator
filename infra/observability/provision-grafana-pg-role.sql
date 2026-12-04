DO $$
DECLARE
  pw text := current_setting('trip.grafana_cost_password', true);
BEGIN
  IF pw IS NULL OR btrim(pw) = '' THEN
    RAISE EXCEPTION 'trip.grafana_cost_password must be set and non-empty';
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'grafana_cost_ro') THEN
    EXECUTE format(
      'CREATE ROLE grafana_cost_ro LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
      pw
    );
  ELSE
    EXECUTE format(
      'ALTER ROLE grafana_cost_ro WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
      pw
    );
  END IF;
END
$$;

ALTER ROLE grafana_cost_ro SET default_transaction_read_only = on;
ALTER ROLE grafana_cost_ro SET statement_timeout = '15s';
ALTER ROLE grafana_cost_ro SET search_path = public;

REVOKE ALL ON SCHEMA public FROM grafana_cost_ro;
GRANT USAGE ON SCHEMA public TO grafana_cost_ro;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM grafana_cost_ro;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM grafana_cost_ro;
GRANT SELECT ON TABLE public.usage_cost_events TO grafana_cost_ro;
GRANT SELECT ON TABLE public.v_project_cost_summary TO grafana_cost_ro;
GRANT SELECT ON TABLE public.v_render_cost_with_project_weather TO grafana_cost_ro;
