#!/usr/bin/env bash
# Start (or stop) a throwaway PostgreSQL server in Docker for the integration tests.
#
#   tools/test_postgres.sh start   # prints the ANEMOMETER_TEST_POSTGRES value to export
#   tools/test_postgres.sh stop    # removes the container and its data
set -euo pipefail

name="${TEST_POSTGRES_CONTAINER:-anemometer-test-postgres}"
image="${TEST_POSTGRES_IMAGE:-postgres:16}"
port="${TEST_POSTGRES_PORT:-35432}"
password=test

case "${1:-start}" in
start)
    if ! docker ps --format '{{.Names}}' | grep -qx "$name"; then
        docker rm -f -v "$name" >/dev/null 2>&1 || true
        docker run -d --name "$name" -p "$port:5432" -e POSTGRES_PASSWORD="$password" \
            "$image" -c shared_preload_libraries=pg_stat_statements \
            -c pg_stat_statements.track=all >/dev/null
    fi
    for _ in $(seq 60); do
        if docker exec "$name" psql -U postgres -c 'SELECT 1' >/dev/null 2>&1; then
            docker exec "$name" psql -U postgres -q \
                -c 'CREATE EXTENSION IF NOT EXISTS pg_stat_statements' >/dev/null
            echo "ANEMOMETER_TEST_POSTGRES=postgres:$password@127.0.0.1:$port"
            exit 0
        fi
        sleep 2
    done
    echo "PostgreSQL did not become ready" >&2
    exit 1
    ;;
stop)
    docker rm -f -v "$name" >/dev/null
    ;;
*)
    echo "usage: $0 start|stop" >&2
    exit 2
    ;;
esac
