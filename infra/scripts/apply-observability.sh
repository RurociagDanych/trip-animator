#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
env_file=${1:-$root/.env}
base=(docker compose --env-file "$env_file" -f "$root/infra/compose.yaml")
stack=("${base[@]}" -f "$root/infra/compose.observability.yaml")
services=(prometheus loki alloy grafana service-probes disk-metrics)
for override in "${@:2}"; do
  stack+=(-f "$override")
done


flag=$("${base[@]}" config --environment | awk '/^OBSERVABILITY_ENABLED=/ {sub(/^[^=]*=/, ""); print}')
case "$flag" in
  true)
    password_file=$(dirname -- "$env_file")/secrets/grafana_admin_password
    if [[ ! -r "$password_file" || ! -s "$password_file" ]] ||
       ! "${base[@]}" config --environment | awk '/^METRICS_TOKEN=./ { found = 1 } END { exit !found }'; then
      printf '%s\n' 'Set METRICS_TOKEN and create secrets/grafana_admin_password before enabling observability.' >&2
      exit 1
    fi
    GRAFANA_ADMIN_PASSWORD=$(<"$password_file")
    if [[ -z "$GRAFANA_ADMIN_PASSWORD" ]]; then
      printf '%s\n' 'The Grafana password file must not be blank.' >&2
      exit 1
    fi
    export GRAFANA_ADMIN_PASSWORD
    pg_costs_pw_file=$(dirname -- "$env_file")/secrets/grafana_pg_costs_password
    if [[ ! -s "$pg_costs_pw_file" ]]; then
      mkdir -p "$(dirname -- "$pg_costs_pw_file")"
      (umask 077 && openssl rand -hex 24 > "$pg_costs_pw_file")
    fi
    GRAFANA_PG_COSTS_PASSWORD=$(<"$pg_costs_pw_file")
    if [[ -z "${GRAFANA_PG_COSTS_PASSWORD//[[:space:]]/}" || "$GRAFANA_PG_COSTS_PASSWORD" == *$'\n'* || "$GRAFANA_PG_COSTS_PASSWORD" == *$'\r'* ]]; then
      printf '%s\n' 'The Grafana Postgres cost password file must be a single non-blank line.' >&2
      exit 1
    fi
    export GRAFANA_PG_COSTS_PASSWORD
    if [[ -z "${COMPOSE_PROJECT_NAME:-}" ]]; then
      COMPOSE_PROJECT_NAME=$("${base[@]}" config | awk '/^name:/ && !found {print $2; found=1}')
      export COMPOSE_PROJECT_NAME
    fi
    pg_user=$("${base[@]}" config --environment | awk '/^POSTGRES_USER=/ {sub(/^[^=]*=/, ""); print}')
    pg_db=$("${base[@]}" config --environment | awk '/^POSTGRES_DB=/ {sub(/^[^=]*=/, ""); print}')
    pg_user=${pg_user:-trip_app}
    pg_db=${pg_db:-trip_animator}
    if "${stack[@]}" ps --services --status running | grep -qx postgres; then
      pw_b64=$(printf '%s' "$GRAFANA_PG_COSTS_PASSWORD" | base64 | tr -d '\n')
      if ! {
        printf "SELECT set_config('trip.grafana_cost_password', convert_from(decode('%s', 'base64'), 'UTF8'), false);\n" "$pw_b64"
        cat "$root/infra/observability/provision-grafana-pg-role.sql"
      } | "${stack[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 -U "$pg_user" -d "$pg_db" -f - >/dev/null; then
        printf '%s\n' 'Failed to provision the grafana_cost_ro PostgreSQL role.' >&2
        exit 1
      fi
    fi
    "${stack[@]}" up -d --no-deps "${services[@]}"
    editor_config=$(dirname -- "$env_file")/secrets/editor_probe.json
    if [[ -s "$editor_config" ]]; then
      EDITOR_PROBE_CONFIG_FILE=$(realpath -- "$editor_config")
      export EDITOR_PROBE_CONFIG_FILE
      "${stack[@]}" up -d --no-deps --force-recreate editor-probe
    else
      "${stack[@]}" stop editor-probe
    fi
    ;;
  false|'')
    "${stack[@]}" stop "${services[@]}" editor-probe
    ;;
  *)
    printf '%s\n' 'OBSERVABILITY_ENABLED must be true or false.' >&2
    exit 1
    ;;
esac
