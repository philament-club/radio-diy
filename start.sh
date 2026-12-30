#!/usr/bin/env bash
# Creates .env with random passwords on the first run, then builds and starts the radio.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -e .env ]; then
  umask 077
  zone=$(cat /etc/timezone 2>/dev/null || readlink /etc/localtime 2>/dev/null | sed 's|.*zoneinfo/||' || true)
  while IFS= read -r l; do
    case $l in *_PASSWORD=) l=$l$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n') ;; esac
    [ "$l" != TZ=UTC ] || l=TZ=${zone:-UTC}
    printf '%s\n' "$l"
  done < .env.example > .env
fi
mkdir -p music data
docker compose up -d --build
echo "Page and studio: see PAGE_LISTEN and STUDIO_LISTEN in .env (http://localhost:8080 and http://localhost:8138 by default)."
