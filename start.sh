#!/usr/bin/env bash
# Creates .env with random passwords on the first run, then builds and starts the radio.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -e .env ]; then
  zone=$(cat /etc/timezone 2>/dev/null || readlink /etc/localtime 2>/dev/null | sed 's|.*zoneinfo/||' || true)
  (umask 077; while IFS= read -r l; do
    case $l in
      *_PASSWORD=) l=$l$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n') ;;
      TZ=UTC) l=TZ=${zone:-UTC} ;;
    esac
    printf '%s\n' "$l"
  done < .env.example > .env)
fi
mkdir -p music data
music=$(sed -n 's/^MUSIC_DIR=//p' .env); music=${music:-./music}
# the sound engine is not root: it needs read access for everyone
if [ -n "$(find "$music" \( -type d ! -perm -005 -o -type f ! -perm -004 \) -print -quit)" ]; then
  echo "Some music cannot be read by the radio. To fix it: chmod -R a+rX \"$music\"" >&2
fi
docker compose up -d --build
echo "Page and studio: see PAGE_LISTEN and STUDIO_LISTEN in .env (http://localhost:8080 and http://localhost:8138 by default)."
