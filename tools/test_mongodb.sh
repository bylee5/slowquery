#!/usr/bin/env bash
# Start (or stop) a throwaway MongoDB server in Docker for the integration tests.
#
#   tools/test_mongodb.sh start   # prints the ANEMOMETER_TEST_MONGODB value to export
#   tools/test_mongodb.sh stop    # removes the container and its data
set -euo pipefail

name="${TEST_MONGODB_CONTAINER:-anemometer-test-mongodb}"
image="${TEST_MONGODB_IMAGE:-mongo:7.0}"
port="${TEST_MONGODB_PORT:-37017}"

case "${1:-start}" in
start)
    if ! docker ps --format '{{.Names}}' | grep -qx "$name"; then
        docker rm -f -v "$name" >/dev/null 2>&1 || true
        docker run -d --name "$name" -p "$port:27017" "$image" >/dev/null
    fi
    for _ in $(seq 60); do
        if docker exec "$name" mongosh --quiet --eval 'db.runCommand({ping: 1}).ok' >/dev/null 2>&1; then
            echo "ANEMOMETER_TEST_MONGODB=mongodb://127.0.0.1:$port"
            exit 0
        fi
        sleep 2
    done
    echo "MongoDB did not become ready" >&2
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
