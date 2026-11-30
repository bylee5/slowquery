#!/usr/bin/env bash
# Start (or stop) a throwaway SQL Server in Docker for the integration tests.
#
#   tools/test_mssql.sh start   # prints the ANEMOMETER_TEST_MSSQL value to export
#   tools/test_mssql.sh stop    # removes the container and its data
set -euo pipefail
# Git Bash on Windows would rewrite /opt/... below into a Windows path.
export MSYS_NO_PATHCONV=1

name="${TEST_MSSQL_CONTAINER:-anemometer-test-mssql}"
image="${TEST_MSSQL_IMAGE:-mcr.microsoft.com/mssql/server:2022-latest}"
port="${TEST_MSSQL_PORT:-31433}"
password='Test_pass_123'

case "${1:-start}" in
start)
    if ! docker ps --format '{{.Names}}' | grep -qx "$name"; then
        docker rm -f -v "$name" >/dev/null 2>&1 || true
        docker run -d --name "$name" -p "$port:1433" \
            -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD="$password" "$image" >/dev/null
    fi
    for _ in $(seq 90); do
        if docker exec "$name" /opt/mssql-tools18/bin/sqlcmd -C -S localhost -U sa \
            -P "$password" -Q 'SELECT 1' >/dev/null 2>&1; then
            echo "ANEMOMETER_TEST_MSSQL=sa:$password@127.0.0.1:$port"
            exit 0
        fi
        sleep 2
    done
    echo "SQL Server did not become ready" >&2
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
