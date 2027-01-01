#!/bin/bash
# End to end on fake tracks: no prod, no real library.
set -euo pipefail
cd "$(dirname "$0")"; here=$PWD
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
export STUDIO_MUSIC=$t/src STUDIO_DATA=$t/data MUSIC=$t/dst BUCKET=$t/src KEEP_FREE_GB=0 STATE=$t/state STUDIO_PUBLISH=$here/server/publish.sh
d="$t/src/library/Café Olé/A \"record\", [vol. 1]"; mkdir -p "$d" "$MUSIC"
# 1 s of silence, 6 s of sound, 2 s of silence
ffmpeg -nostdin -loglevel error -f lavfi -i "sine=440:d=6" -af "volume=-6dB,adelay=1000,apad=pad_dur=2" -metadata title='Say "yes" \ no' -metadata album='A record (1987)' -metadata date=1987 -metadata originaldate=1969-09-26 "$d/01 Olé.flac"
ffmpeg -nostdin -loglevel error -f lavfi -i "sine=880:d=5" -metadata title=Two "$d/02 Two.mp3"
# embedded cover: no network call in the test
ffmpeg -nostdin -loglevel error -f lavfi -i color=red:s=300x300 -frames:v 1 "$t/p.png"
for f in "$d/01 Olé.flac" "$d/02 Two.mp3"; do ffmpeg -nostdin -loglevel error -i "$f" -i "$t/p.png" -map 0 -map 1 -c:a copy -disposition:v attached_pic "$t/x.${f##*.}"; mv "$t/x.${f##*.}" "$f"; done
# safety net: no test may reach the real server
mkdir "$t/net"; printf '#!/bin/sh\necho "A TEST CALLS A REAL SERVER" >&2; exit 1\n' > "$t/net/ssh"; chmod +x "$t/net/ssh"; export PATH="$t/net:$PATH"
export STUDIO_REMOTE= STUDIO_STATE=file:///dev/null STUDIO_SITE="file://$t"
./studio.py search ole > "$t/list"
[ "$(wc -l < "$t/list")" = 2 ]
./studio.py queue "$t/list"
m=$MUSIC/file.m3u; cat "$m"
[ "$(grep -c ^annotate: "$m")" = 2 ]
grep -qE 'liq_cue_in="0\.(8|9)[0-9]*",liq_cue_out="9\.0' "$m" # its album goes on: the closing pause stays
grep -qF 'title="Say \"yes\" \\ no"' "$m"
[ -s "$MUSIC/library/Café Olé/A \"record\", [vol. 1]/01 Olé.flac" ]
refuse() { if "$@" 2>/dev/null; then echo "WRONGLY ACCEPTED: $*"; exit 1; fi; }  # "! cmd" escapes set -e
before=$(sha1sum < "$m")
echo 'library/absent.mp3' > "$t/l"; refuse ./studio.py queue "$t/l"
echo 'annotate:a="b":/music/library/../../x' > "$t/l"; refuse server/publish.sh file < "$t/l"
echo 'annotate:a="b":/music/library/absent.mp3' > "$t/l"; refuse server/publish.sh file < "$t/l"
# a booby-trapped line inside a valid list, then a disk too full
for trap_line in 'process:touch x' 'http://example.test/a.mp3' '/etc/passwd' 'annotate:a="b":/etc/passwd' 'annotate:a="b":process:x":/music/library/a'; do
  { cat "$m"; echo "$trap_line"; } > "$t/l"; refuse server/publish.sh file < "$t/l"
done
rm -r "$MUSIC/library"
KEEP_FREE_GB=9999999 refuse server/publish.sh file < "$m"
[ "$before" = "$(sha1sum < "$m")" ]
# queue additions: what liquidsoap has left is kept, without duplicates; an unsent change of the owner's survives
grep ^annotate: "$m" | tail -1 | tr -d '\n' > "$STATE/file.m3u"; one=$(head -1 "$t/list"); two=$(tail -1 "$t/list"); order() { sed -n 's~^annotate:.*:/music/~~p' "$m"; }
draft() { python3 -c 'import json,sys; d = json.load(open(sys.argv[1])); print("|".join(d["set"]) + " / " + "|".join(d["base"]))' "$STUDIO_DATA/draft.json"; }
echo "$one" | ./studio.py queue --prepend -; [ "$(order)" = "$one"$'\n'"$two" ]; [ "$(draft)" = "$one|$two / $one|$two" ]
echo "$one" | ./studio.py queue --append -; [ "$(order)" = "$two"$'\n'"$one" ]
python3 -c 'import json,sys; json.dump({"set": [], "base": [sys.argv[2]]}, open(sys.argv[1], "w"))' "$STUDIO_DATA/draft.json" "$two"
./studio.py queue --prepend "$t/list"; [ "$(order)" = "$(cat "$t/list")" ]; [ "$(draft)" = "$one|$two / $one|$two" ]
echo "$two" | ./studio.py queue --prepend -; [ "$(order)" = "$two" ]; rm "$STATE/file.m3u"; refuse ./studio.py queue --prepend /dev/null
# reserve: name order, duplicate refused; empty queue accepted, empty reserve not
mkdir -p "$STUDIO_DATA/reserve"; tail -1 "$t/list" > "$STUDIO_DATA/reserve/02 Night.txt"; head -1 "$t/list" > "$STUDIO_DATA/reserve/01 Morning.txt"
./studio.py sets
[ "$(grep -o 'set="[^"]*"' "$MUSIC/dj.m3u" | tr '\n' ' ')" = 'set="Morning" set="Night" ' ]
: > "$t/empty"; ./studio.py queue "$t/empty"; [ "$(cat "$m")" = '#EXTM3U' ]
# the reserve restarts after its last played track
key=$(grep -o 'track_id="[^"]*"' "$MUSIC/dj.m3u" | head -1 | cut -d'"' -f2)
echo "{\"upcoming\":[],\"played\":[\"{\\\"track_id\\\":\\\"$key\\\",\\\"by\\\":\\\"dj\\\",\\\"start\\\":1}\"]}" > "$t/state.json"
STUDIO_STATE="file://$t/state.json" ./studio.py sets
[ "$(grep -o 'set="[^"]*"' "$MUSIC/dj.m3u" | tr '\n' ' ')" = 'set="Night" set="Morning" ' ]
# personal playlist: stable token, sound served, never on air; removed person = revoked link
before=$(sha1sum < "$MUSIC/dj.m3u"); mkdir -p "$STUDIO_DATA/personal/tom" "$STUDIO_DATA/personal/zoe"
cp "$t/list" "$STUDIO_DATA/personal/tom/01 Evening.txt"; tail -1 "$t/list" > "$STUDIO_DATA/personal/zoe/01 One.txt"
./studio.py personal > "$t/links"; j=$(grep ^tom "$t/links" | grep -oE '[0-9a-f]{32}$')
grep -q '"first_name": "Tom".*"name": "Evening"' "$STATE/public/personal/$j.json"; [ "$(grep -c ^annotate: "$MUSIC/personal.m3u")" = 2 ]
[ "$before" = "$(sha1sum < "$MUSIC/dj.m3u")" ]
# the same track in two sets is fine, twice in one set is not
cp "$t/list" "$STUDIO_DATA/personal/tom/02 Night.txt"; ./studio.py personal >/dev/null
python3 -c 'import json,sys; s = json.load(open(sys.argv[1]))["sets"]; assert [x["name"] for x in s] == ["Evening", "Night"] and s[0]["tracks"] == s[1]["tracks"] and len(s[0]["tracks"]) == 2' "$STATE/public/personal/$j.json"
cat "$t/list" "$t/list" > "$STUDIO_DATA/personal/tom/02 Night.txt"; refuse ./studio.py personal; rm "$STUDIO_DATA/personal/tom/02 Night.txt"
# from the studio: create, save, rename, delete; a refusal or a failed publication changes nothing
python3 - "$t/list" "$STATE/public/personal" <<'PY'
import sys, json, studio
from pathlib import Path
paths = studio.parse_list(open(sys.argv[1]).read()); public = Path(sys.argv[2]); c = studio.change_personal
sets = lambda who: next((x for x in studio.personal_sets() if x["name"] == who), None)
page = lambda who: json.loads((public / (sets(who)["link"].split("=")[1] + ".json")).read_text())
def refused(*a, **k):
    before = studio.personal_sets()
    try: c(*a, **k)
    except studio.StudioError: return studio.personal_sets() == before
c("create", "zoë", "01 Morning", paths); assert page("zoë")["first_name"] == "Zoë" and len(page("zoë")["sets"][0]["tracks"]) == 2
c("save", "zoë", "01 Morning", paths[:1]); assert len(page("zoë")["sets"][0]["tracks"]) == 1
assert refused("delete", "zoë", "01 Morning")
c("create", "zoë", "02 Evening", paths); link = sets("zoë")["link"]; c("rename", "zoë", "02 Evening", new="Night"); assert [s["name"] for s in page("zoë")["sets"]] == ["Morning", "Night"] and sets("zoë")["link"] == link
for a in (("create", "zoë", "03 morning", paths), ("save", "zoë", "09 Nothing", paths), ("save", "zoë", "01 Morning", []), ("create", "../x", "01 A", paths), ("create", "zoë", "../../x", paths), ("create", "Zoë", "01 A", paths)): assert refused(*a), a
assert refused("rename", "zoë", "02 Night", new="Morning") and refused("rename", "zoë", "02 Night", new="a/b")
everything = lambda: sorted(str(x) for x in studio.DATA.rglob("*.txt"))
files = everything()
for bad in ("../../reserve/99 intrus", "01 a/../../../reserve/99 intrus", "/tmp/99 intrus", "01 a\\b", "01 a\nb"):
    assert refused("create", "zoë", bad, paths) and refused("save", "zoë", bad, paths) and refused("delete", "zoë", bad) and refused("rename", "zoë", bad, new="B"), bad
for bad in ("../../reserve/99 intrus", "x/01 b", ""): assert refused("rename", "zoë", "02 Night", new=bad), bad
assert everything() == files
real, studio.push = studio.push, lambda *a: (_ for _ in ()).throw(studio.StudioError("down"))
assert refused("save", "zoë", "01 Morning", paths) and refused("create", "max", "01 A", paths) and refused("delete", "zoë", "02 Night") and refused("rename", "zoë", "02 Night", new="Evening")
studio.push = real; c("delete", "zoë", "02 Night"); assert len(page("zoë")["sets"]) == 1 and list((studio.DATA / "personal-removed/zoë").glob("02 Night*"))
PY
rm -r "$STUDIO_DATA/personal/zoë"
rm -r "$STUDIO_DATA/personal/zoe"; ./studio.py personal | grep -q "$j"; [ "$(ls "$STATE/public/personal")" = "$j.json" ]
# hearts: only known and still liked tracks are collected
echo "{\"hearts\":{\"$key\":[1,1767000000],\"974c39e68a67\":[0,1767000000],\"ffffffffffff\":[1,1],\"../x\":[1,1]}}" > "$t/memory.json"
STUDIO_SITE="file://$t" ./studio.py hearts >/dev/null; [ "$(grep -c tom "$STUDIO_DATA/hearts.jsonl")" = 1 ]; grep -q '"person": "tom"' "$STUDIO_DATA/hearts.jsonl"
# hearts and requests without a link: content written by anyone, bounded, one booby-trapped file does not block the others
mkdir -p "$t/mem/anonymous"; printf '%30000s' | tr ' ' '[' > "$t/mem/anonymous/a.json"; echo '{"requests":[["x",1e999,""]],"hearts":5}' > "$t/mem/anonymous/b.json"
echo "{\"hearts\":{\"$key\":[1,9999999999]},\"requests\":[[\"Nina\\n Simone\",$(date +%s),\"Zoë\"],[\"old\",1000,\"\"]]}" > "$t/mem/anonymous/c.json"
STUDIO_MEMORY="$t/mem" ./studio.py hearts --raw 2>/dev/null | grep '"a listener"' | grep -q "\"$(date +%Y-%m-%d)"
STUDIO_MEMORY="$t/mem" python3 -c 'import studio; d = studio.wishes(); assert [(x["text"], x["person"]) for x in d] == [("Nina Simone", "Zoë")], d' 2>/dev/null
# listening places: for the owner only, never in the totals
echo '{"when":1,"page":1,"places":[{"country":"FR","city":"Lyon","n":2,"here":1},{"country":null,"city":null,"n":1,"here":0}]}' > "$t/listeners.json"
STUDIO_MEMORY="$t/mem" python3 -c 'import studio; l = studio.dashboard(names=True)["places"]; assert [x["city"] for x in l] == ["Lyon", ""], l; assert "places" not in studio.dashboard()' 2>/dev/null
refuse server/publish.sh dj < "$t/empty"
cat "$t/list" "$t/list" > "$STUDIO_DATA/reserve/01 Morning.txt"; refuse ./studio.py sets
# shared links: stable short name, sound linked, preview escaped
p=$STATE/public/tracks; [ "$(readlink "$p/$key.flac")" = "/music/$(head -1 "$t/list")" ]; cmp "$p/$key.json" "$p/say-yes-no.json"
grep -qF '"album": "A record", "year": 1969' "$p/$key.json"
grep -qF 'content="Say &quot;yes&quot;' "$p/say-yes-no.og"; ! grep -q library "$p/say-yes-no.json"
[ "$(ls "$STATE/public/covers" | wc -l)" = 2 ]; grep -q 'ink="#111111"' "$MUSIC/dj.m3u"
# laptop → online studio: upload, dry run without effect, conflict refused without losing anything
export STUDIO_REMOTE="env STUDIO_REMOTE= STUDIO_DATA=$STUDIO_DATA $here/studio.py"; mkdir "$t/laptop"; cp "$STUDIO_DATA/index.json" "$t/laptop/"
tail -1 "$t/list" > "$STUDIO_DATA/reserve/01 Morning.txt"; rm "$STUDIO_DATA/reserve/02 Night.txt"
remote() { STUDIO_DATA="$t/laptop" ./studio.py "$@"; }
remote pull; cmp "$t/laptop/reserve/01 Morning.txt" "$STUDIO_DATA/reserve/01 Morning.txt"
cp "$t/list" "$t/laptop/reserve/01 Morning.txt"; remote sets --dry-run | grep -c ^annotate: | grep -qx 2; [ "$(wc -l < "$STUDIO_DATA/reserve/01 Morning.txt")" = 1 ]
remote sets; cmp "$t/laptop/reserve/01 Morning.txt" "$STUDIO_DATA/reserve/01 Morning.txt"; [ "$(grep -c ^annotate: "$MUSIC/dj.m3u")" = 2 ]
head -1 "$t/list" > "$STUDIO_DATA/reserve/01 Morning.txt"; tail -1 "$t/list" > "$t/laptop/reserve/01 Morning.txt"; refuse remote sets
[ "$(cat "$STUDIO_DATA/reserve/01 Morning.txt")" = "$(head -1 "$t/list")" ]
remote personal | grep -q "$j"; remote queue "$t/empty"; remote hearts; remote index 2>/dev/null; export STUDIO_REMOTE=
# online, a track missing from the server comes from the bucket
mkdir -p "$t/server" "$t/new"; cp "$STUDIO_DATA/index.json" "$t/new/"
STUDIO_BUCKET="$t/src" STUDIO_MUSIC="$t/server" STUDIO_DATA="$t/new" ./studio.py queue --dry-run "$t/list" | grep -c ^annotate: | grep -qx 2; [ "$(find "$t/server" -type f | wc -l)" = 2 ]
# online studio guard: only allowed devices, only its own page can write
port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
STUDIO_PORT=$port STUDIO_HOST=studio.test STUDIO_ALLOWED=192.0.2.2 STUDIO_STATE="file://$t/state.json" STUDIO_SITE="file://$t" ./studio.py >/dev/null 2>&1 & server_pid=$!
trap 'kill $server_pid 2>/dev/null; rm -rf "$t"' EXIT
for _ in $(seq 50); do curl -s -o /dev/null http://127.0.0.1:$port/healthz && break; sleep .1; done
expect() { local v=$1 u=$2; shift 2; [ "$(curl -s -o "$t/response" -w '%{http_code}' "$@" "http://127.0.0.1:$port$u")" = "$v" ] || { echo "EXPECTED $v: $u $*"; exit 1; }; }
h=(-H 'Host: studio.test'); ok=("${h[@]}" -H 'X-Forwarded-For: 1.2.3.4, 192.0.2.2'); js=(-H 'Content-Type: application/json' -d '{"set":[],"base":[]}')
expect 200 / "${ok[@]}"; expect 403 / "${h[@]}"; expect 403 / "${h[@]}" -H 'X-Forwarded-For: 192.0.2.2, 1.2.3.4'; expect 403 / "${h[@]}" -H 'X-Forwarded-For: 192.0.2.5'
expect 403 / -H 'X-Forwarded-For: 192.0.2.2'; expect 403 /api/draft "${ok[@]}" "${js[@]}"; expect 403 /api/draft "${ok[@]}" -H 'Origin: https://other.test' "${js[@]}"
expect 403 /api/draft "${ok[@]}" -H 'Origin: https://studio.test' -d '{"set":[],"base":[]}'; expect 200 /api/draft "${ok[@]}" -H 'Origin: https://studio.test' "${js[@]}"
expect 200 /api/dashboard "${ok[@]}"; grep -q '"person": "tom"' "$t/response"; expect 200 /api/totals; ! grep -qE 'person|requests|places|picks|[0-9a-f]{32}' "$t/response"; expect 200 /api/dashboard; ! grep -qE 'person|requests|places|picks|[0-9a-f]{32}' "$t/response"; expect 403 /api/state
# new set from the studio: created and sent, never over another, nor outside the reserve
one=$(head -1 "$t/list"); create() { expect "$1" /api/sets "${ok[@]}" -H 'Origin: https://studio.test' -H 'Content-Type: application/json' -d "{\"name\":\"$2\",\"set\":[$3],\"is_new\":true}"; }
one=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$one"); create 200 '07 Beach, olé' "$one"
[ -s "$STUDIO_DATA/reserve/07 Beach, olé.txt" ]; grep -q 'set="Beach, olé"' "$MUSIC/dj.m3u"
create 400 '08 beach, Olé' "$one"; create 400 '08 Empty' ''; create 400 '08 ../../x' "$one"; create 400 'No number' "$one"; [ ! -e "$STUDIO_DATA/x.txt" ]
# announcement: shown on the page, survives a reload, removed on request; refused when too long
say() { expect "$1" /api/announcement "${ok[@]}" -H 'Origin: https://studio.test' -H 'Content-Type: application/json' -d "$2"; }
say 200 '{"text":" Tonight,\n 8 pm: <b>funk</b> ","minutes":60}'; grep -qF '"text": "Tonight, 8 pm: <b>funk</b>"' "$STATE/public/announcement/announcement.json"
expect 200 /api/state "${ok[@]}"; grep -q '"announcement": {"text"' "$t/response"
say 400 "{\"text\":\"$(printf '%201s' | tr ' ' x)\",\"minutes\":60}"; say 400 '{"text":"x","minutes":-1}'; grep -q funk "$STATE/public/announcement/announcement.json"
say 200 '{"text":"","minutes":0}'; [ "$(cat "$STATE/public/announcement/announcement.json")" = '{}' ]
# removed tracks: gone from the sets on air, files untouched, and back on request
gone=$(tail -1 "$t/list" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read().strip()))')
printf '%s\n' "$(tail -1 "$t/list")" > "$STUDIO_DATA/reserve/01 Morning.txt"; before=$(cat "$STUDIO_DATA"/reserve/*.txt)
rid() { expect "$1" /api/remove "${ok[@]}" -H 'Origin: https://studio.test' -H 'Content-Type: application/json' -d "{\"paths\":[$2],\"out\":$3}"; }
rid 200 "$gone" true; [ "$(grep -c ^annotate: "$MUSIC/dj.m3u")" = 1 ]; [ "$before" = "$(cat "$STUDIO_DATA"/reserve/*.txt)" ]
expect 200 /api/index "${ok[@]}"; grep -q '"out": true' "$t/response"
rid 400 "$one" true; [ "$(grep -c ^annotate: "$MUSIC/dj.m3u")" = 1 ]; rid 400 '"library/absent.mp3"' true
rid 200 "$gone" false; [ "$(grep -c ^annotate: "$MUSIC/dj.m3u")" = 2 ]
# hashtags: the owner's come first on the page, with the drawing of the DJ's label if there is one; a bad one changes nothing
tag() { expect "$1" /api/tags "${ok[@]}" -H 'Origin: https://studio.test' -H 'Content-Type: application/json' -d "{\"paths\":[$2],\"add\":[$3],\"drop\":[$4]}"; }
entry() { grep -qF "$1" "$STATE/public/tracks/$(python3 -c 'import json,sys,studio; print(studio.track_key(json.loads(sys.argv[1])))' "$gone" 2>/dev/null).json"; }
echo '{"bass":{"emoji":"🔊","genres":[]}}' > "$STUDIO_DATA/labels.json"
tag 200 "$gone" '"#Old School","bass"' ''; entry '"tags": ["#old-school", "🔊 bass"]'; expect 200 /api/index "${ok[@]}"; grep -qF '"tags": ["old-school", "bass"]' "$t/response"
tag 200 "$gone" '"bass"' '"old-school"'; entry '"tags": ["🔊 bass"]'; tag 400 "$gone" '"<b>"' ''; tag 400 "$gone" '"a1","a2","a3","a4","a5","a6","a7","a8"' ''; tag 400 '"library/absent.mp3"' '"x"' ''; entry '"tags": ["🔊 bass"]'
tag 200 "$gone" '' '"bass"'; entry '"tags": []'; [ "$(cat "$STUDIO_DATA/tags.json")" = '{}' ]; rm "$STUDIO_DATA/labels.json"
python3 -c 'import studio
studio.genres = lambda: (lambda f: ["funk"], {}); studio.labels = lambda: {"x-y": {"emoji": "E", "artists": ["C2C"]}, "groove": {"emoji": "F", "genres": ["funk"]}, "whole": {"emoji": "G", "albums": ["library/A/B"]}}
assert studio.tagger()({"p": "library/A/B/01 x.mp3", "a": "C2C feat. Z"}) == ["E x y", "F groove", "G whole"] and studio.tagger()({"p": "library/A/C/01 x.mp3", "a": "Z"}) == ["F groove"]' 2>/dev/null
# the owner's queue: a stretch of one of the DJ's sets carries its name, two tracks in a row by chance do not
python3 -c 'import studio
studio.reserve_sets = lambda: [{"name": "07 Beach", "set": list("abcd")}, {"name": "08 Night", "set": list("xyz")}]; studio.prepare = lambda paths, by, names: names
assert studio.prepare_queue(list("qbcdxya")) == dict.fromkeys("bcd", "Beach") and studio.prepare_queue([]) == {}'
# playback: an album in order keeps its pauses, and one volume where the sound runs through the join
STUDIO_REMOTE= python3 - <<'PY'
import studio
t = lambda gain, head=.3, queue=.3, start=0, end=100: {"gain": gain, "lufs": -14, "head": [head], "tail": [queue], "start": start, "end": end}
A = {"a/01 x.mp3": t(-2, start=1), "a/02 x.mp3": t(-4), "a/03 x.mp3": t(-3, queue=0, end=98), "a/04 x.mp3": t(-1, head=0, start=.5, queue=0, end=82), "a/05 x.mp3": t(0), "b/07 x.mp3": t(1, end=97), "b/08 x.mp3": t(9), "l/_Full concerts/c/01 x.mp3": t(1), "l/_Full concerts/c/02 x.mp3": t(9, head=0)}
studio.analyze, studio.track = A.get, lambda p: {"d": 100}
r = studio.playback(list(A))
assert [x["gain"] for x in r] == [-3.5, -3.5, -3.5, -1, 0, 1, 9, 1, 1], r
assert [x["start"] for x in r] == [1, 0, 0, 0, 0, 0, 0, 0, 0], r
assert [x["end"] for x in r] == [100, 100, 100, 82, 100, 97, 100, 100, 100], r
assert studio.playback([]) == [] and A["a/03 x.mp3"]["end"] == 98
PY
# history: kept beyond what the radio remembers, sent once, without a second line for a track already there
python3 - "$t/list" > "$t/hist-state.json" <<'PY'
import json, sys, time, studio
p = open(sys.argv[1]).read().split("\n")[0]
row = {"start": time.time() - 900, "artist": "x", "title": "x", "track_id": studio.track_key(p), "by": "dj", "set": "s", "seconds": 1.0, "live": False, "resumed": False}
print(json.dumps({"upcoming": [], "played": [json.dumps(row), json.dumps(row | {"resumed": True, "start": 1}), json.dumps(row | {"track_id": "000000000000"})]}))
PY
for i in 1 2; do STUDIO_STATE="file://$t/hist-state.json" STUDIO_REMOTE= python3 -c 'import studio; studio.sync_history()'; done
python3 -c 'import json,sys; h = json.load(open(sys.argv[1])); assert len(h) == 1 and h[0]["sound"] and "library" not in str(h), h' "$STATE/public/history/history.json"
# video sources: a link at the right second, the channel named; no address from elsewhere on the public page
python3 - <<'PY'
import studio
ok = {"id": "aB3-_567890", "t": 75, "ch": "A channel", "cu": "https://www.youtube.com/@a.channel"}
assert studio.video_of("x", {"x": ok}) == {"video": {"url": "https://youtu.be/aB3-_567890?t=75", "by": "A channel", "home": ok["cu"]}} and studio.video_of("y", {"x": ok}) == {}
g = lambda v: studio.check_genres({"artists": {"A": ["funk"]}, "videos": {"x": v}})
g(ok); g({"id": ok["id"]})
for bad in {"id": "court"}, {"t": 3}, ok | {"t": -1}, ok | {"t": "75"}, ok | {"cu": "javascript:alert(1)"}, ok | {"cu": "https://www.youtube.com.example.test/"}, ok | {"ch": 3}, "x":
    try: g(bad)
    except studio.StudioError: continue
    raise AssertionError(bad)
PY
# corrections: shown over the tags at once, gone when removed; anything else is refused
STUDIO_REMOTE= python3 - <<'PY'
import studio
p, before = next(iter(studio.index().items()))
send = lambda c: studio.save("genres.json", studio.check_genres({"artists": {"A": ["funk"]}, "corrections": c}))
send({p: {"a": "The Meters", "t": "Good Old Funky Music"}})
assert studio.track(p) == before | {"a": "The Meters", "t": "Good Old Funky Music"}
for bad in {"p": "x"}, {}, {"a": ""}, {"t": "a\nb"}, {"year": "1976"}, "x":
    try: send({p: bad})
    except studio.StudioError: continue
    raise AssertionError(bad)
send({}); assert studio.track(p) == before
PY
# covers: a track's own goes before its folder's
STUDIO_REMOTE= python3 - <<'PY'
import hashlib, studio
p = next(iter(studio.index())); name = lambda x: f"covers/{hashlib.sha1(x.encode()).hexdigest()[:16]}.json"
folder = studio.cover(p); studio.save(name(p), folder | {"image": "own.webp"})
assert studio.cover(p)["image"] == "own.webp"
(studio.DATA / name(p)).unlink(); assert studio.cover(p) == folder
PY
# genres: the most precise list wins; a malformed file is refused and the good one stays
STUDIO_REMOTE= python3 -c 'import json,studio; f = {"p": "library/A/B/01 x.mp3", "a": "A"}; g = {"artists": {"A": ["rock"]}, "albums": {"library/A/B": ["live"]}, "tracks": {}, "synonyms": {}}
studio.save("genres.json", g); assert studio.genres()[0](f) == ["live"] and studio.genres()[0](f | {"p": "library/A/C/01 x.mp3"}) == ["rock"]'
echo '{"artists":{"A":["funk"]},"synonyms":{"g":"funk"}}' | STUDIO_REMOTE= ./studio.py receive-genres; ! echo '{"artists":{"A":"funk"}}' | STUDIO_REMOTE= ./studio.py receive-genres 2>/dev/null; grep -q funk "$STUDIO_DATA/genres.json"
expect 200 /api/index "${ok[@]}"; grep -q '"g": \[' "$t/response"
# audience: totals only, nothing else goes through; a missing file is not an error
echo '{"since":"2026-12-28","days":[{"day":"2026-12-28","seconds":60,"sessions":1,"peak":1,"ip":"192.0.2.1"}],"hours":[0,60],"periods":{"1":{"seconds":60,"sessions":1,"listeners":1,"average":60,"median":null},"7":{"seconds":60,"sessions":1,"listeners":1,"average":60,"median":60},"30":{"seconds":60,"sessions":1,"listeners":1,"average":60,"median":60}},"record":{"n":1,"at":null}}' > "$t/audience.json"
STUDIO_MEMORY="$t/mem" python3 -c 'import studio; a = studio.dashboard(names=True)["audience"]; assert a["days"][0]["seconds"] == 60 and a["periods"]["1"]["median"] is None and "192" not in str(a), a; assert "audience" not in studio.dashboard()' 2>/dev/null
# picks: known tracks only, most replayed first, for the owner only
echo "{\"tracks\":[{\"key\":\"$key\",\"again\":2,\"shared\":0,\"ip\":\"192.0.2.1\"},{\"key\":\"ffffffffffff\",\"again\":9,\"shared\":9}]}" > "$t/picks.json"
STUDIO_MEMORY="$t/mem" python3 -c 'import studio; p = studio.dashboard(names=True)["picks"]; assert [x["n"] for x in p["again"]] == [2] and p["shared"] == [] and "192" not in str(p), p; assert "picks" not in studio.dashboard()'
rm "$t/audience.json"; STUDIO_MEMORY="$t/mem" python3 -c 'import studio; assert studio.dashboard(names=True)["audience"] is None' 2>/dev/null
# skip: only the track on air, never during a live, and nothing but a key reaches the radio
printf 0123456789ab | server/publish.sh skip; [ "$(cat "$MUSIC/skip")" = 0123456789ab ]
printf '../../etc/x' > "$t/l"; refuse server/publish.sh skip < "$t/l"; [ "$(cat "$MUSIC/skip")" = 0123456789ab ]
python3 - <<'PY'
import studio
sent = []; studio.push = lambda *a: sent.append(a)
now = {"track_id": "aaaaaaaaaaaa"}; studio.on_air = lambda: {"now": now}
def refused(key):
    try: studio.skip(key)
    except studio.StudioError: return True
assert refused("bbbbbbbbbbbb") and refused("") and refused(None)
studio.skip("aaaaaaaaaaaa"); assert sent == [("skip", b"aaaaaaaaaaaa")]
now["live"] = True; assert refused("aaaaaaaaaaaa") and len(sent) == 1
PY
# schedule: tracks sent ahead with their slot, public programme without tracks; overlap, past and nonsense refused
ev() { expect "$1" "$2" "${ok[@]}" -H 'Origin: https://studio.test' -H 'Content-Type: application/json' -d "$3"; }
slot() { ev "$1" /api/schedule "{\"tracks\":[$2],\"name\":\"$3\",\"date\":\"$4\",\"from\":\"$5\",\"to\":\"$6\",\"weekly\":$7}"; }
code() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[-1]["id"])' "$STUDIO_DATA/schedule.json"; }
shows() { python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1]))))' "$STATE/public/schedule/schedule.json"; }
in2=$(date -d '2 days' +%F); slot 200 "$gone" 'Night <funk>' "$in2" 22:00 01:30 true; id=$(code)
[ "$(grep -c "by=\"programme\",set=\"Night <funk>\".*slot_from=\"$(date -d "$in2 22:00" +%s)\",slot_to=\"$(date -d "$in2 22:00 210 minutes" +%s)\"" "$MUSIC/slots.m3u")" = 1 ]; ! grep -q slot_once "$MUSIC/slots.m3u"
[ "$(shows)" -ge 4 ]; ! grep -q library "$STATE/public/schedule/schedule.json"; grep -q '"open": false' "$STATE/public/schedule/schedule.json"
slot 400 "$gone" Twice "$(date -d '9 days' +%F)" 23:00 23:30 false; slot 400 "$gone" Yesterday "$(date -d '2 days ago' +%F)" 10:00 11:00 false
slot 400 "$gone" Wrong "$in2" 25:00 26:00 false; slot 400 "$gone" Wrong 2027-02-31 10:00 11:00 false; slot 400 "$gone" '' "$in2" 10:00 11:00 false; slot 400 '"library/absent.mp3"' Wrong "$in2" 10:00 11:00 false
# without an end, a slot plays its tracks once; empty, it is neither played nor shown; its tracks and its time change separately
n=$(shows); slot 200 '' Olé "$in2" 10:00 '' false; one_off=$(code); [ "$(shows)" = "$n" ]; ! grep -q Olé "$MUSIC/slots.m3u"
ev 200 /api/schedule "{\"id\":\"$one_off\",\"tracks\":[$gone,$gone]}"; [ "$(grep -c 'set="Olé".*slot_once="1"' "$MUSIC/slots.m3u")" = 1 ]; [ "$(shows)" = "$((n + 1))" ]
ev 200 /api/schedule "{\"id\":\"$one_off\",\"from\":\"12:00\"}"; grep -q "set=\"Olé\".*slot_from=\"$(date -d "$in2 12:00" +%s)\"" "$MUSIC/slots.m3u"; ev 400 /api/schedule '{"id":"absent","from":"12:00"}'
# a word for the slot, another for a single week; a change of time keeps them
w=$(date -d "$in2 -$(($(date -d "$in2" +%u) - 1)) days" +%F); ev 200 /api/schedule "{\"id\":\"$id\",\"text\":\" Some  funk \",\"notes\":{\"$w\":\"Guest\",\"2020-01-06\":\"old\"}}"; ev 200 /api/schedule "{\"id\":\"$id\",\"to\":\"01:00\"}"
python3 -c 'import json,sys; l = [x for x in json.load(open(sys.argv[1])) if x["weekly"]]; assert [(x["text"], x["note"]) for x in l[:2]] == [("Some funk", "Guest"), ("Some funk", "")], l' "$STATE/public/schedule/schedule.json"; ! grep -q old "$STUDIO_DATA/schedule.json"
ev 400 /api/schedule "{\"id\":\"$id\",\"text\":\"$(printf 'a%.0s' {1..301})\"}"; ev 400 /api/schedule "{\"id\":\"$id\",\"notes\":{\"zz\":\"a\"}}"
# the same programme for calendar apps: short lines, special characters escaped, one lasting name per date
python3 - "$STATE/public" <<'PY'
import json, sys
raw = open(sys.argv[1] + "/calendar/calendar.ics", "rb").read(); public = json.load(open(sys.argv[1] + "/schedule/schedule.json"))
assert raw.startswith(b"BEGIN:VCALENDAR\r\n") and raw.endswith(b"END:VCALENDAR\r\n") and all(len(l) <= 75 for l in raw.split(b"\r\n"))
lines = raw.decode().replace("\r\n ", "").split("\r\n"); uids = [l for l in lines if l.startswith("UID:")]
assert len(uids) == len(set(uids)) == len(public) and any(l.startswith("DESCRIPTION:") and "\\n\\nGuest\\n\\n" in l for l in lines), lines
import studio
one = studio.ics([{"id": "a", "name": "Oh, café ; \\o/" + "ß" * 60, "dj": True, "from": 0, "to": 60, "text": "", "note": ""}]).decode().replace("\r\n ", "")
assert "SUMMARY:🤖 Oh\\, café \\; \\\\o/ß" in one and "DTSTART:19700101T000000Z\r\nDTEND:19700101T000100Z" in one, one
PY
# the resident DJ fills weekly slots, not the owner's
STUDIO_REMOTE= ./studio.py events | grep -q "^$id .*every week  Night <funk>"; tail -1 "$t/list" | STUDIO_REMOTE= ./studio.py event "$id" - >/dev/null; ! tail -1 "$t/list" | STUDIO_REMOTE= ./studio.py event "$one_off" - 2>/dev/null
STUDIO_REMOTE= ./studio.py note "$id" "Tonight's  café guest" | grep -q "$(date -d "$in2" +%Y-%m-%d)"; grep -q "\"note\": \"Tonight's caf\\\\u00e9 guest\"\|\"note\": \"Tonight's café guest\"" "$STATE/public/schedule/schedule.json"; STUDIO_REMOTE= ./studio.py note "$one_off" 'One night only' >/dev/null; grep -q '"text": "One night only"' "$STATE/public/schedule/schedule.json"; STUDIO_REMOTE= ./studio.py events "$one_off" | grep -A2 '^Text: One night only$' | grep -q '^library/'; printf '' | STUDIO_REMOTE= ./studio.py note "$id" - >/dev/null; ! grep -q "café guest" "$STATE/public/schedule/schedule.json"
# no longer weekly: the word of its week joins the general one, and stays when it is weekly again
STUDIO_REMOTE= ./studio.py note "$id" "Tonight's café guest" >/dev/null; for v in false true; do ev 200 /api/schedule "{\"id\":\"$id\",\"weekly\":$v}"; STUDIO_REMOTE= ./studio.py events "$id" | grep -q "^Text: Some funk Tonight's café guest$"; done
# a text sent in place of the date is refused, and an empty word never stands in for a new one
! STUDIO_REMOTE= ./studio.py note "$id" "" --date "Some funk" 2>/dev/null || exit 1; STUDIO_REMOTE= ./studio.py events "$id" | grep -q "^Text: Some funk Tonight's café guest$"
STUDIO_REMOTE= ./studio.py note "$id" "A word" | grep -q "^Noted"; STUDIO_REMOTE= ./studio.py note "$id" "" | grep -q "^Text removed"
for i in "$id" "$one_off"; do ev 200 /api/unschedule "{\"id\":\"$i\"}"; done; [ "$(cat "$MUSIC/slots.m3u")" = '#EXTM3U' ]; [ "$(cat "$STATE/public/schedule/schedule.json")" = '[]' ]
python3 -c 'import studio; f = studio.follows_on; d = "library/Daft Punk"
assert f(d + "/Discovery/02 A.flac", d + ", DJ Sneak/Discovery/03 B.flac") and f(d + "/Discovery/02 A.flac", d + "/Discovery/03 B.flac")
assert not f(d + "/Best of/02 A.flac", "library/Air/Best of/03 B.flac") and not f(d + "/Discovery/02 A.flac", d + "/Homework/03 B.flac") and not f(d + "/Discovery/02 A.flac", d + "/Discovery/04 B.flac")' 2>/dev/null
TZ=Europe/Paris python3 -c 'import studio; from datetime import datetime as d; o = studio.occurrences({"date": "2027-03-27", "from": "20:00", "to": "22:00", "weekly": True, "tracks": []}, 0, d(2027, 4, 5).timestamp()); assert [d.fromtimestamp(a).hour for a, _, _ in o] == [20, 20], o' 2>/dev/null
# a weekly slot has one list per week, a week without its own replays the last one; the DJ picks in chosen sets, once and for all
python3 - <<'PY'
import json, studio, time
from datetime import datetime, timedelta
paths = list(studio.index()); one, two = paths[:2]
sent = {}; studio.push = lambda kind, data: sent.__setitem__(kind, data.decode()) or ""; studio.send = lambda kind, lines: sent.__setitem__(kind, lines)
day = lambda n: (datetime.now() + timedelta(days=n)).strftime("%Y-%m-%d")
monday = lambda n: studio.week_of((datetime.now() + timedelta(days=n)).timestamp())
get = lambda name: next(e for e in studio.schedule() if e["name"] == name)
def refused(f, *a):
    try: f(*a)
    except studio.StudioError: return True
# written before lists had a date
# one-off slots already played stay at hand, latest first
gone = lambda n, **k: {"id": f"{-n:08}", "name": str(n), "tracks": [one], "date": day(n), "from": "10:00", "to": "", "weekly": False} | k
studio.save("schedule.json", [gone(-3), gone(-2), gone(-9, weekly=True), gone(2)])
assert [e["name"] for e in studio.past_slots()] == ["-2", "-3"] and sorted(e["name"] for e in studio.schedule()) == ["-9", "2"]
studio.save("schedule.json", [{"id": "aaaaaaaa", "name": "Old", "tracks": [one], "date": day(-12), "from": "10:00", "to": "", "weekly": True}])
e = get("Old"); assert e["lists"] == {monday(2): [one]} and e["tracks"] == [one]
studio.fill_slot("aaaaaaaa", [two], day(9)); e = get("Old")
assert e["lists"] == {monday(2): [one], monday(9): [two]} and e["tracks"] == [one]
s = next(s for s in studio.slots() if s["id"] == "aaaaaaaa"); at = lambda n: datetime.fromisoformat(day(n) + " 10:00").timestamp()
assert [studio.slot_tracks(s, at(n)) for n in (2, 9, 16)] == [[one], [two], [two]]
assert refused(studio.fill_slot, "aaaaaaaa", [two], day(-20)) and refused(studio.fill_slot, "aaaaaaaa", [two], "tomorrow") and refused(studio.set_slot, {"id": "aaaaaaaa", "tracks": [two], "week": day(400)})
studio.set_slot({"id": "aaaaaaaa", "tracks": [], "week": monday(9)}); assert list(get("Old")["lists"]) == [monday(2)]
studio.set_slot({"id": "aaaaaaaa", "weekly": False, "date": day(2)}); assert get("Old")["tracks"] == [one] and not get("Old")["lists"]
# sets to pick from
names = [studio.unnumbered(s["name"]) for s in studio.reserve_sets()]; funk = {"name": "Funk", "date": day(3), "from": "20:00", "to": "20:30", "weekly": True, "sets": names}
assert refused(studio.set_slot, funk | {"sets": ["absent"]})
studio.set_slot(funk); e = get("Funk"); first = e["tracks"]; assert sorted(first) == sorted({p for s in studio.reserve_sets() for p in s["set"]}) and e["auto"] == [monday(3)], e
studio.sync_schedule(); assert get("Funk")["tracks"] == first and "Funk" in sent["schedule"]
studio.fill_slot(e["id"], [two]); e = get("Funk"); assert e["tracks"] == [two] and not e["auto"]
studio.set_slot({"id": e["id"], "from": "19:00"}); assert get("Funk")["tracks"] == [two]
studio.set_slot({"id": e["id"], "tracks": []}); assert get("Funk")["auto"] == [monday(3)]
studio.set_slot(funk | {"weekly": False, "date": day(5), "name": "Alone"}); e = get("Alone"); assert e["tracks"] and e["auto"] == [""]
studio.fill_slot(e["id"], [one]); assert get("Alone")["tracks"] == [one]
# no end time: about two hours, and announced even before the list is written
studio.set_slot(funk | {"to": "", "date": day(20), "weekly": False, "name": "No end"}); e = get("No end"); assert not e["tracks"]
studio.sync_schedule(); assert [(x["to"] - x["from"], x["open"], x["dj"]) for x in json.loads(sent["schedule"]) if x["name"] == "No end"] == [(7200, True, True)]
studio.set_slot({"id": e["id"], "date": day(6)}); assert get("No end")["tracks"] and get("No end")["auto"] == [""]
# turns between sets, never the same track twice, an artist comes back as late as possible
studio.track = lambda p: {"a": p[:2], "d": 200, "p": p}; pool = {k: [f"{k}{a}{n}" for a in "wxyz" for n in range(10)] for k in "ab"}
studio.index = lambda: {p: 1 for l in pool.values() for p in l}; studio.reserve_sets = lambda: [{"name": f"0{i} {k}", "set": l} for i, (k, l) in enumerate(pool.items())]
for k in range(200):
    l = studio.arrange(["a", "b"], 7200, k); assert len(l) == len(set(l)) == 36 and {p[0] for p in l} == {"a", "b"} and all(x[:2] != y[:2] for x, y in zip(l, l[1:])), l
assert studio.arrange(["a", "b"], 7200, 1) == studio.arrange(["a", "b"], 7200, 1) and len(studio.arrange(["a"], 1e6, 1)) == 40 and studio.arrange(["nothing"], 7200, 1) == []
# albums and single artists stay out of the rotation, and the reserve resumes after the last set of the rotation; alone, they still play
studio.reserve_sets = lambda: [{"name": n, "set": s} for n, s in (("01 Mix", ["m/x/1", "n/y/2"]), ("02 Album", ["o/z/1", "o/z/2"]), ("03 Mix bis", ["p/x/1", "q/y/2"]))]
studio.track = lambda p: {"a": p.split("/")[0]}
assert [s["name"] for s in studio.rotation()] == ["01 Mix", "03 Mix bis"]
studio.on_air = lambda: {"played": [{"track_id": "q2", "set": "Album", "by": "dj"}, {"track_id": "n2", "set": "Mix", "by": "dj"}]}
r = studio.resume_reserve([f'annotate:track_id="{c}",set="{n}":x' for c, n in (("m1", "Mix"), ("n2", "Mix"), ("p1", "Mix bis"), ("q2", "Mix bis"))]); assert 'track_id="p1"' in r[0], r
# heard two days ago, even in a slot: it waits behind the others; four days ago: it is back in its place
import time
studio.on_air = lambda: {"played": [{"track_id": c, "set": "x", "by": "programme", "start": time.time() - d * 86400} for c, d in (("a", 1), ("b", 2), ("c", 4))]}
r = studio.resume_reserve([f'annotate:track_id="{c}",set="Mix":x' for c in "abcd"]); assert [l.split('"')[1] for l in r] == list("cdba"), r
studio.reserve_sets = lambda: [{"name": "02 Album", "set": ["o/z/1", "o/z/2"]}]; assert len(studio.rotation()) == 1
studio.save("schedule.json", [])
PY
# cleanup, only if space runs short: an old unlisted track goes, the one in slots.m3u stays; no library folder, no error
mkdir -p "$t/m/bin" "$t/m/library"; touch "$t/m/library/kept.mp3" "$t/m/library/old.mp3"
echo 'annotate:title="x":/music/library/kept.mp3' > "$t/m/slots.m3u"
sed 's/-ctime +0/-ctime -1/' server/publish.sh > "$t/m/bin/publish.sh"
echo '#EXTM3U' | CLEANUP_GB=0 MUSIC="$t/m" bash "$t/m/bin/publish.sh" file
[ -e "$t/m/library/old.mp3" ]
sleep 0.1; touch "$t/m/library/recent.mp3"; mkdir "$t/fake"
printf '#!/bin/bash\n[ -e "%s" ] && echo 1 || echo 99000000000\n' "$t/m/library/old.mp3" > "$t/fake/df"; chmod +x "$t/fake/df"
echo '#EXTM3U' | PATH="$t/fake:$PATH" CLEANUP_GB=14 MUSIC="$t/m" bash "$t/m/bin/publish.sh" file
[ "$(ls "$t/m/library" | tr '\n' ' ')" = "kept.mp3 recent.mp3 " ]
echo '#EXTM3U' | CLEANUP_GB=9999999 MUSIC="$t/m" bash "$t/m/bin/publish.sh" file
[ "$(ls "$t/m/library")" = kept.mp3 ]
rm -r "$t/m/library"; echo '#EXTM3U' | MUSIC="$t/m" server/publish.sh file
# the DJ's sets go on after the last track still there: it may have been removed, or be 80 tracks of the owner's ago
python3 - <<'PY'
import studio
L = lambda c, s: f'annotate:artist="x",track_id="{c}",by="dj",set="{s}",seconds="1":/music/x'
lines, P = [L("a1", "A"), L("a2", "A"), L("b1", "B"), L("a1", "B"), L("b2", 'C \\"c\\"')], lambda c, s, by="dj": {"track_id": c, "set": s, "by": by}
def first(played, hist=()):
    studio.on_air, studio.load, studio.reserve_sets = lambda: {"played": played}, lambda n, d=None: list(hist), lambda: []
    r = studio.resume_reserve(lines); assert sorted(r) == sorted(lines); return r[0]
for played, hist, i in ([], (), 0), ([P("a1", "B")], (), 4), ([P("zz", "B"), P("b1", "B")], (), 3), ([P("b2", "A"), P("a1", "A")], (), 1), ([P("x", "", "owner")] * 80, [P("a1", "A"), P("a2", "A")], 2), ([P("a2", "Renamed")], (), 2), ([P("b2", 'C "c"')], (), 0):
    assert first(played, hist) == lines[i], (played[-1:], hist)
PY
# a mix changes its order after each turn, an album never does
python3 - <<'PY'
import studio
sets = {"Mix": [f"m{i % 6}/{i}" for i in range(24)], "Album": [f"z/{i}" for i in range(12)]}; box, sent, air = {}, [], ["Mix"]
studio.track = lambda p: {"a": "Artist " + p.split("/")[0], "p": p}; studio.load = lambda n, d=None: box.get(n, d); studio.save = box.__setitem__
studio.on_air = lambda: {"played": [{"by": "owner", "set": "x"}, {"by": "dj", "set": air[0]}]}
studio.reserve_sets = lambda: [{"name": f"0{i} {n}", "set": l} for i, (n, l) in enumerate(sets.items())]
studio.prepare = lambda l, by, name: [(name, p) for p in l]; studio.send = lambda k, l: sent.append(l)
order = lambda n: [p for name, p in sent[-1] if name == n]
studio.turn_sets(); assert order("Mix") == sets["Mix"]; studio.turn_sets(); assert len(sent) == 1
seen = [sets["Mix"]]
for name in ("Album", "Mix") * 3:
    air[0] = name; studio.turn_sets(); m = order("Mix"); assert not order("Album") and sorted(m) == sorted(sets["Mix"]) and (m[0], m[-1]) == ("m0/0", "m5/23")
    assert all(a.split("/")[0] != b.split("/")[0] for a, b in zip(m[:-1], m[1:-1])), m
    if name == "Album":
        assert m not in seen; seen.append(m)
    else:
        assert m == seen[-1]
PY
# mix: never two clashing sets, close neighbours, same artist more than an hour apart
python3 - studio.html > "$t/m.mjs" <<'PY'
import re, sys
h = open(sys.argv[1]).read()
print(re.search(r"^const fold = .*", h, re.M)[0]); print(h[h.index("// --- Mix"):h.index("// --- Commands")])
PY
cat >> "$t/m.mjs" <<'JS'
import assert from 'node:assert'
const names = [...'abcdef']
// shuffle: the same tracks, another order, a frequent artist spread from end to end
const list = Array.from({ length: 30 }, (_, i) => ({ p: `t${i}`, a: i < 6 ? `Big feat. ${i}` : `a${i}` })), orders = new Set()
for (let k = 0; k < 200; k++) {
  const l = shuffle(list), at = l.flatMap((p, i) => +p.slice(1) < 6 ? [i] : []); orders.add(l.join())
  assert.deepEqual([...l].sort(), list.map(x => x.p).sort()); assert(at[5] - at[0] > 15, at)
}
assert(orders.size > 190)
for (const a of names) for (const b of names) assert(!(matches(0, a, b) && matches(1, a, b)), `${a} / ${b}`)
const sets = names.map(name => ({ name, tracks: Array.from({ length: 20 }, (_, i) => ({ p: `${name}#${i}`, a: `${name} ${i % 12}`, d: 240 })) })), of = p => p.replace(/#\d+$/, '')
for (let k = 0; k < 500; k++) {
  const already = k % 2 ? [sets[k % 6].tracks[0]] : [], { tracks, names } = mix(sets, already), all = [...already.map(x => x.p), ...tracks], h = {}
  assert(tracks.length >= 20 && new Set(all).size === all.length && names.length <= 4)
  all.forEach((p, i) => {
    const s = of(p), a = `${s} ${+p.match(/\d+$/)[0] % 12}`; assert(!(i - h[a] < 15)); h[a] = i
    if (i) assert(of(all[i - 1]) === s || matches(0, of(all[i - 1]), s)); assert(!all.some(q => matches(1, of(q), s)))
  })
}
JS
node "$t/m.mjs"
echo OK
