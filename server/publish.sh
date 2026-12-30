#!/bin/bash
# Run by the studio. Takes a list on standard input.
#   publish file: the owner's queue (may be empty)           publish dj: the resident DJ's reserve
#   publish file-prepend | file-append: adds to what is left of the owner's queue, without duplicates, and prints the new queue
#   publish personal: tracks of the personal playlists (never on air)
#   publish covers | tracks: a tar archive of covers, or of entries for shared links
#   publish people: a tar archive, one playlist per token; a token absent from the archive is revoked
#   publish slots: tracks of the scheduled slots (may be empty)   publish schedule: the public programme, as JSON
#   publish calendar: the same programme for calendar apps, as iCalendar
#   publish skip: key of the track on air, to cut it short
#   publish announcement: the banner on the public page, as JSON ({} removes it)
set -euo pipefail
export LC_ALL=C.UTF-8
MUSIC=${MUSIC:-/music}
STATE=${STATE:-/state}
BUCKET=${BUCKET:-none:}
KEEP_FREE_GB=${KEEP_FREE_GB:-2}
CLEANUP_GB=${CLEANUP_GB:-0}

case "${1:-}" in file|file-prepend|file-append|dj|skip|personal|covers|tracks|people|announcement|schedule|calendar|history|slots) target=$1 ;; *) echo "Usage: publish file|file-prepend|file-append|dj|skip|personal|covers|tracks|people|announcement|schedule|calendar|history|slots" >&2; exit 2 ;; esac

if [ "$target" = announcement ] || [ "$target" = schedule ] || [ "$target" = calendar ] || [ "$target" = history ]; then
  # Ahead of the lock: a long publication must not hold it back.
  # Its own folder: public/ belongs to liquidsoap, and root in the studio container cannot write there.
  d=$STATE/public/$target; mkdir -p "$d"; new=$(mktemp "$d/.XXXXXX")
  max=65536; ext=json; case $target in history) max=2000000 ;; calendar) max=2000000; ext=ics ;; esac
  head -c "$max" > "$new"; chmod 644 "$new"; mv "$new" "$d/$target.$ext"
  exit 0
fi

if [ "$target" = skip ]; then
  key=$(head -c 12); [[ $key =~ ^[0-9a-f]{12}$ ]] || { echo "Unknown track." >&2; exit 1; }
  new=$(mktemp "$MUSIC/.skip.XXXXXX"); echo "$key" > "$new"; chmod 644 "$new"; mv "$new" "$MUSIC/skip"
  exit 0
fi

exec 9>"$MUSIC/.publish.lock"
flock -w 600 9 || { echo "Another publication is running." >&2; exit 1; }
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
case $target in covers) pattern='^[0-9a-f]{16}\.(webp|jpg)$' ;; tracks) pattern='^[a-z0-9-]+\.(json|og)$' ;; people) pattern='^[0-9a-f]{32}\.json$' ;; *) pattern= ;; esac
add=; case $target in file-*) add=${target#file-}; target=file ;; esac
dest=$target; [ "$target" != people ] || dest=personal
if [ -n "$pattern" ]; then
  mkdir "$tmp/j"; tar -xf - -C "$tmp/j" --no-same-owner --no-same-permissions
  mkdir -p "$STATE/public/$dest"; chmod 755 "$STATE/public/$dest"
  for f in "$tmp"/j/*; do
    if [ -f "$f" ] && [ ! -L "$f" ] && [[ $(basename "$f") =~ $pattern ]]; then install -m 644 "$f" "$STATE/public/$dest/"; fi
  done
  if [ "$target" = people ]; then
    for f in "$STATE/public/personal"/*.json; do [ -f "$tmp/j/$(basename "$f")" ] || rm -f -- "$f"; done
  fi
  exit 0
fi
cat > "$tmp/list"
# An unrecognised line must stop everything: liquidsoap would run a "process:" or follow a URL.
line_re='^annotate:([a-z_]+="([^"\\]|\\.)*",?)+:/music/(library/.+)$'
if grep -vE '^(#.*)?$' "$tmp/list" | grep -qvE "$line_re"; then echo "Line refused in the list." >&2; exit 1; fi
sed -nE "s~$line_re~\3~p" "$tmp/list" | sort -u > "$tmp/files"
[ "$target" = file ] || [ "$target" = slots ] || [ -s "$tmp/files" ] || { echo "Empty list." >&2; exit 1; }
if grep -qE '(^|/)\.\.(/|$)' "$tmp/files"; then echo "Path refused." >&2; exit 1; fi

while IFS= read -r f; do [ -s "$MUSIC/$f" ] || printf '%s\n' "$f"; done < "$tmp/files" > "$tmp/missing"
if [ -s "$tmp/missing" ]; then
  weight=$(rclone size "$BUCKET" --files-from-raw "$tmp/missing" --json | grep -oE '"bytes":[0-9]+' | tr -dc 0-9)
  free=$(df --output=avail -B1 "$MUSIC" | tail -1 | tr -dc 0-9)
  if [ $((free - weight)) -lt $((KEEP_FREE_GB * 1000000000)) ]; then echo "Not enough room on the server for this set." >&2; exit 1; fi
  rclone copy "$BUCKET" "$MUSIC" --files-from-raw "$tmp/missing" --transfers 4 >&2
fi

while IFS= read -r f; do
  [ -s "$MUSIC/$f" ] || { echo "Track missing from the music folder: $f" >&2; exit 1; }
done < "$tmp/files"
# Only where needed: chmod changes ctime, which dates the track's arrival for the cleanup.
[ ! -d "$MUSIC/library" ] || find "$MUSIC/library" \( -type f ! -perm -444 -o -type d ! -perm -555 \) -exec chmod a+rX {} + || echo "Some tracks cannot be read by the radio, check their permissions." >&2

# Sound for shared links: one symlink per key to the file, readable by the web page (/music is mounted there)
mkdir -p "$STATE/public/tracks"; chmod 755 "$STATE/public/tracks"
sed -nE 's~^annotate:.*[:,]track_id="([0-9a-f]{12})".*:/music/(library/.+)$~\1|\2~p' "$tmp/list" | while IFS='|' read -r c f; do
  e=${f##*.}; ln -sfn "/music/$f" "$STATE/public/tracks/$c.${e,,}"
done

# Liquidsoap keeps what is left of the queue in $STATE/file.m3u: read it only now, a long download may have let tracks go by.
if [ -n "$add" ]; then
  left=$STATE/file.m3u; [ -f "$left" ] || left=/dev/null
  [ "$add" = prepend ] && order=("$tmp/list" "$left") || order=("$left" "$tmp/list")
  awk '{ p = $0; sub(/^.*:\/music\//, "", p) } /^annotate:/ && !seen[p]++' "${order[@]}" > "$tmp/merged"
  { echo '#EXTM3U'; cat "$tmp/merged"; } > "$tmp/list"
  sed -nE "s~$line_re~\3~p" "$tmp/list"
fi

# Same folder as the target: the mv must be atomic, the radio watches this file.
install -m 644 "$tmp/list" "$MUSIC/.$target.m3u.tmp"
mv "$MUSIC/.$target.m3u.tmp" "$MUSIC/$target.m3u"

# Cleanup: a played track stays, for shared links. If space runs short, the oldest unlisted ones go first.
[ -d "$MUSIC/library" ] || exit 0
{ cat "$MUSIC"/{file,dj,slots,personal}.m3u 2>/dev/null || true; } | sed -nE "s~$line_re~\3~p" | sort -u > "$tmp/keep"
(cd "$MUSIC" && find library -type f -ctime +0 -printf '%C@ %p\n' | sort -n | cut -d' ' -f2-) > "$tmp/oldest"
while IFS= read -r f; do
  [ "$(df --output=avail -B1 "$MUSIC" | tail -1 | tr -dc 0-9)" -lt $((CLEANUP_GB * 1000000000)) ] || break
  grep -qxF -- "$f" "$tmp/keep" || rm -f -- "$MUSIC/$f"
done < "$tmp/oldest"
