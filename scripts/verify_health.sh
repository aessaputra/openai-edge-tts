#!/usr/bin/env bash
set -euo pipefail

url=${1:?usage: verify_health.sh <health-url> [attempts] [interval-seconds]}
attempts=${2:-60}
interval=${3:-15}

for i in $(seq 1 "$attempts"); do
  if curl -fsS --max-time 10 "$url" | grep -Eq '"status": *"ok"'; then
    echo "healthy"
    exit 0
  fi
  echo "attempt $i/$attempts: waiting for healthy response"
  sleep "$interval"
done

echo "health check failed" >&2
exit 1
