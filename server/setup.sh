#!/usr/bin/env bash
# Run once at each start by docker compose, as root.
set -euo pipefail
for name in file dj slots; do [ -e /music/$name.m3u ] || install -m 644 /dev/null /music/$name.m3u; done
[ -e /music/skip ] || install -m 644 /dev/null /music/skip
# mount point of the music, inside a volume the others mount read-only
mkdir -p /music/library
mkdir -p /state/public/{covers,tracks,personal,announcement,schedule,calendar,history} /state/memory
chmod 755 /state /state/public /state/public/{covers,tracks,personal,announcement,schedule,calendar,history}
# written by liquidsoap (100:101 in its image) and by nginx (101:101)
chown 100:101 /state /state/public
chown 101:101 /state/memory; chmod 700 /state/memory
