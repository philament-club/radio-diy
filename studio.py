#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["mutagen", "pillow"]
# ///
"""The radio's studio: prepares playlists and publishes them.

  ./studio.py                        starts the studio, http://localhost:8138
  ./studio.py index [LIST]           reads the library again (with LIST: only adds these tracks)
  ./studio.py genres                 checks data/genres.json (genres and moods, for the search)
  ./studio.py search simone sinner   shows the paths found
  ./studio.py queue list.txt         replaces the owner's queue (one library/... path per line, "-" = standard input)
      --prepend | --append           adds to what is left of it, right after the current track or at the end, without duplicates
  ./studio.py sets                   sends all the DJ's sets (data/reserve/NN Name.txt), in name order
  ./studio.py personal               sends the personal playlists (data/personal/<name>/NN Name.txt) and shows their links
      --dry-run                      for these three: prepares and shows, sends nothing
  ./studio.py events [CODE]          the programme's slots: code, day, length, tracks (with CODE: its text and tracks)
  ./studio.py event CODE list.txt    fills the next time of a weekly slot, or of one that picks from sets
      --date 2027-01-07              for "event" and "note": another week
  ./studio.py note CODE "Some words" its words on the page (empty = removes them); if weekly, for the next time only
  ./studio.py hearts                 collects the hearts into data/hearts.jsonl
  ./studio.py pull                   fetches the sets of the online studio, before changing them here

With STUDIO_REMOTE set (a command that runs studio.py elsewhere, over ssh for instance), these commands are passed on to that studio.
"""
import argparse, array, base64, colorsys, gzip, hashlib, html, io, json, math, os, random, re, secrets, shlex, shutil, subprocess, sys, tarfile, tempfile, threading, time, unicodedata, urllib.error, urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("STUDIO_MUSIC", HERE / "music"))
DATA = Path(os.environ.get("STUDIO_DATA", HERE / "data"))
PUBLISH = shlex.split(os.environ.get("STUDIO_PUBLISH", f"bash {shlex.quote(str(HERE / 'server/publish.sh'))}"))
SITE = os.environ.get("STUDIO_SITE", "http://localhost:8080")
STATE = os.environ.get("STUDIO_STATE", "http://localhost:8080/state.json")
PORT = int(os.environ.get("STUDIO_PORT", 8138))
# Online: served name, listen address, and the only allowed addresses (your own devices, on a VPN for instance).
HOSTS = os.environ.get("STUDIO_HOST", f"127.0.0.1:{PORT},localhost:{PORT}").split(",")
LISTEN = os.environ.get("STUDIO_LISTEN", "127.0.0.1")
ALLOWED = set(filter(None, os.environ.get("STUDIO_ALLOWED", "").split(",")))
ORIGINS = [("https://" if ALLOWED else "http://") + h for h in HOSTS]
BUCKET = os.environ.get("STUDIO_BUCKET")
MEMORY = os.environ.get("STUDIO_MEMORY")
REMOTE = shlex.split(os.environ.get("STUDIO_REMOTE", ""))
TARGET_LUFS = -14
MAX_PEAK = -1
TYPES = {".mp3": "audio/mpeg", ".flac": "audio/flac", ".m4a": "audio/mp4", ".ogg": "audio/ogg",
         ".opus": "audio/ogg", ".wma": "audio/x-ms-wma", ".wav": "audio/wav"}
HZ = 4000
EXCERPT = 12
SILENCE_THRESHOLD = -50  # dB, after gain: a quiet file must not lose its intro


class StudioError(Exception):
    pass


def load(name, default):
    try:
        return json.loads((DATA / name).read_text())
    except FileNotFoundError:
        return default


def save(name, value):
    f = DATA / name
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False))
    tmp.replace(f)


# --- Library

def release(m, folder):
    """Album and year. The original release comes before the folder's year, often that of a reissue."""
    tags = {}
    for k, v in (m.tags or {}).items() if m else ():
        v = v[0] if isinstance(v, list) and v else v
        tags[re.sub(r"[^a-z©]", "", str(k).lower().rsplit(":", 1)[-1])] = v.decode(errors="replace") if isinstance(v, bytes) else str(v)
    first = lambda *keys: next((tags[k] for k in keys if tags.get(k)), "")
    clean = lambda s: " ".join(re.sub(r"( [(\[]\d{4}[)\]])+$", "", s).split())
    in_folder = re.search(r" \((\d{4})\)$", folder)
    # the folder name is curated, except for the characters Windows refuses
    album = clean(folder) if in_folder and "_" not in folder else clean(first("talb", "album", "©alb", "wmalbumtitle"))
    if re.search(r"^(unknown album|unknown|unsorted|untitled)", album, re.I):
        album = ""
    years = [first("tdor", "tory", "originaldate", "originalyear", "wmoriginalreleaseyear", "wmoriginalreleasetime"),
             in_folder[1] if in_folder else "", first("tdrc", "tyer", "date", "year", "©day", "wmyear")]
    return album, next((int(y[0]) for s in years if (y := re.search(r"(19|20)\d\d", s))), 0)


def track_info(path, size, mtime):
    import mutagen
    p = Path(path)
    a, t, d, album, year = "", "", 0, "", 0
    try:
        m = mutagen.File(ROOT / path, easy=True)
        d = m.info.length
        tags = m.tags or {}
        tag = lambda *keys: next((str(tags[c][0]) for c in keys if c in tags), "")
        a, t = tag("artist", "Author", "WM/AlbumArtist"), tag("title", "Title")
        album, year = release(mutagen.File(ROOT / path), p.parent.name)
    except Exception as e:
        print(f"  unreadable tags: {path} ({e})", file=sys.stderr)
    t = t or re.sub(r"^[\d-]+ ", "", p.stem)
    if not a and p.parts[1] == "_Unsorted" and (m := re.fullmatch(r"(?!\d+ -)(.+?) ?- (.+)", t)):
        a, t = m[1], m[2]
    folder = p.parts[2 if p.parts[1] == "_Unsorted" else 1]
    # the folder of a mixed bag may carry someone's name, and the artist is public
    return {"p": path, "a": a or ("Unknown artist" if re.match("unsorted", folder, re.I) else folder), "t": t,
            "al": p.parent.name, "album": album, "year": year, "d": round(d, 1), "s": size, "m": mtime}


def build_index(playlist=None):
    """With a list, only those new tracks come in: the others are not in the bucket yet."""
    if not (ROOT / "library").is_dir():
        raise StudioError(f"Library not found: {ROOT / 'library'}")
    known = {f["p"]: f for f in load("index.json", [])}
    listed = set(Path(playlist).read_text().splitlines()) if playlist else set()
    allowed = playlist and known.keys() | listed
    lines = []
    for folder, _, names in os.walk(ROOT / "library"):
        for n in names:
            if Path(n).suffix.lower() in TYPES:
                f = Path(folder, n)
                p = f.relative_to(ROOT).as_posix()
                if allowed and p not in allowed:
                    continue
                st = f.stat()
                lines.append((p, st.st_size, int(st.st_mtime)))

    def entry(x):
        c = known.get(x[0]) if x[0] not in listed else None  # new tags can leave size and date unchanged
        return c if c and "year" in c and (c["s"], c["m"]) == x[1:] else track_info(*x)
    with ThreadPoolExecutor(8) as ex:
        index = sorted(ex.map(entry, lines), key=lambda f: f["p"].casefold())
    save("index.json", index)
    print(f"{len(index)} tracks indexed", file=sys.stderr)
    return index


_index = (0, {})


def corrections():
    """The DJ's {path: {a, t, album, year}}, over poor tags: the files stay as they are. Online, they come with the genres."""
    sent = load("genres.json", {})
    return sent["corrections"] if "corrections" in sent else load("corrections.json", {})


def index():
    global _index
    f = DATA / "index.json"
    if not f.exists():
        build_index()
    # `./studio.py index` may run while the page is open
    if (m := [x.stat().st_mtime_ns for x in (f, DATA / "genres.json", DATA / "corrections.json") if x.exists()]) != _index[0]:
        fixed = corrections()
        _index = (m, {x["p"]: x | fixed.get(x["p"], {}) for x in load("index.json", [])})
    return _index[1]


def track(p):
    try:
        return index()[p]
    except KeyError:
        raise StudioError(f"Not in the library: {p}")


def fold(s):
    return "".join(c for c in unicodedata.normalize("NFD", s) if not unicodedata.combining(c)).lower()


def genres():
    """The resident DJ's genres and moods. The most precise list wins: track, then album folder, then artist."""
    g = {"artists": {}, "albums": {}, "tracks": {}, "synonyms": {}} | load("genres.json", {})
    def of(f):
        folders = [str(d) for d in Path(f["p"]).parents]
        return g["tracks"].get(f["p"]) or next((g["albums"][d] for d in folders if d in g["albums"]), None) or g["artists"].get(f["a"], [])
    return of, g["synonyms"]


_tags = threading.Lock()


def labels():
    """The DJ's hashtags that have a drawing (pictos.py): {name: emoji, genres, artists, albums}. Online, they come with the genres."""
    return load("genres.json", {}).get("labels") or load("labels.json", {})


def labeller():
    """The labels a track gets by itself, from its genres, artist or album."""
    of, all_labels = genres()[0], labels()
    def names(f):
        g, folder = of(f), str(Path(f["p"]).parent)
        return [n for n, l in all_labels.items() if set(g) & set(l.get("genres", [])) or f["a"].startswith(tuple(l.get("artists", []))) or folder in l.get("albums", [])]
    return names


def tagger():
    """the owner's hashtags, then the DJ's up to four in all, as shown on the page."""
    own, auto, drawn = load("tags.json", {}), labeller(), labels()
    def shown(f):
        mine = own.get(f["p"], [])
        return [f"{drawn[t]['emoji']} {t.replace('-', ' ')}" if t in drawn else f"#{t}" for t in [*dict.fromkeys(mine + auto(f))][:max(4, len(mine))]]
    return shown


def video_of(p, videos):
    """The video a track comes from, or shows it: link at the right second, and whose channel it is."""
    if v := videos.get(p):
        return {"video": {"url": f"https://youtu.be/{v['id']}" + (f"?t={v['t']}" if v.get("t") else ""), "by": v.get("ch", ""), "home": v.get("cu", "")}}
    return {}


def clean_tag(t):
    return re.sub(r"[\s-]+", "-", str(t).lower().replace("’", "'").lstrip("# ").strip())


def change_tags(paths, add, drop):
    add, drop = [*map(clean_tag, add)], [*map(clean_tag, drop)]
    if not all(re.fullmatch(r"[^\W_][\w'&-]{0,29}", t) for t in add):
        raise StudioError("A hashtag is made of letters, digits and dashes, 30 characters at most.")
    with _tags:
        before = load("tags.json", {})
        after = dict(before)
        for p in paths:
            after[p] = [*dict.fromkeys([t for t in before.get(p, []) if t not in drop] + add)]
            if len(after[p]) > 8:
                raise StudioError(f"Eight hashtags at most per track: “{track(p)['t']}” would have too many.")
        save("tags.json", {p: l for p, l in after.items() if l})
        try:
            refresh_pages(paths)
        except BaseException:
            save("tags.json", before)
            raise
        return {p: after[p] for p in paths}


def check_genres(g):
    lists = [l for k in ("artists", "albums", "tracks") for l in g.get(k, {}).values()]
    if not lists or not all(isinstance(l, list) and all(isinstance(x, str) and 0 < len(x) <= 30 for x in l) for l in lists) or not all(isinstance(x, str) for x in g.get("synonyms", {}).values()):
        raise StudioError("genres.json does not have the right shape.")
    if not all(isinstance(l.get("emoji"), str) and n == clean_tag(n) for n, l in g.get("labels", {}).items()):
        raise StudioError("labels.json does not have the right shape.")
    # these addresses end up on the public page
    for p, v in g.get("videos", {}).items():
        if not (isinstance(v, dict) and re.fullmatch(r"[\w-]{11}", str(v.get("id")), re.A) and type(v.get("t", 0)) is int and v.get("t", 0) >= 0
                and isinstance(v.get("ch", ""), str) and len(v.get("ch", "")) <= 100 and re.fullmatch(r"(https://www\.youtube\.com/[^\s\"'<>]{1,150})?", v.get("cu", ""))):
            raise StudioError(f"sources-youtube.json is malformed: {p}")
    for p, c in g.get("corrections", {}).items():
        if not (isinstance(c, dict) and c and c.keys() <= {"a", "t", "album", "year"} and type(c.get("year", 0)) is int
                and all(isinstance(c[k], str) and c[k].strip() and c[k].isprintable() and len(c[k]) <= 200 for k in c.keys() - {"year"})):
            raise StudioError(f"corrections.json is malformed: {p}")
    return g


def search(words):
    words = [fold(m) for m in words]
    return [f for f in index().values() if all(m in fold(f"{f['a']} {f['t']} {f['p']}") for m in words)]


# --- Sound

def peaks(pcm, n):
    step = max(1, len(pcm) / n)
    chunks = (pcm[int(i * step):int((i + 1) * step)] for i in range(n))
    return [round(max(map(abs, b), default=0) / 32768, 2) for b in chunks]


def energy(pcm, n):
    """Sound energy, stretched between quiet and loud passages: a compressed track's peaks draw a wall."""
    step = max(1, len(pcm) // n)
    # one sample in 7 is enough for the eye
    v = [(sum(x * x for x in t) / len(t)) ** .5 for i in range(n) if len(t := pcm[i * step:(i + 1) * step:7])]
    low, high = sorted(v)[len(v) // 10] * .8, max(v)
    return [round(max(.04, min(1, x / high * .15 + .85 * (x - low) / (high - low or 1))), 2) for x in v]


_bucket = threading.Lock()


def audio_file(p):
    """A track's file. Online, the server only has those already played: the rest comes from the bucket on demand."""
    f = ROOT / track(p)["p"]
    if BUCKET and not f.exists():
        with _bucket:
            if not f.exists():
                if shutil.disk_usage(ROOT).free < 10e9:
                    raise StudioError("The server lacks room to load this track.")
                r = subprocess.run(["rclone", "copyto", f"{BUCKET}/{p}", str(f)], capture_output=True, timeout=300)
                if r.returncode or not f.exists():
                    raise StudioError("This track is not on the server yet.")
    return f


def analyze(p):
    f = track(p)
    cache = "analyses/" + hashlib.sha1(f"v5|{TARGET_LUFS}|{SILENCE_THRESHOLD}|{p}|{f['s']}|{f['m']}".encode()).hexdigest() + ".json"
    if a := load(cache, None):
        return a
    r = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-i", str(audio_file(p)), "-map", "0:a:0", "-af",
         "ebur128=framelog=quiet:peak=true", "-ac", "1", "-ar", str(HZ), "-f", "s16le", "-"],
        capture_output=True)
    log = r.stderr.decode(errors="replace")
    pcm = array.array("h", r.stdout[:len(r.stdout) // 2 * 2])
    lufs = re.findall(r"I:\s+(-?[\d.]+) LUFS", log)
    duration = len(pcm) / HZ
    if not lufs or duration < 1 or float(lufs[-1]) <= -70:
        raise StudioError(f"Unreadable or silent track: {f['a']}, {f['t']}")
    peak = float(re.findall(r"Peak:\s+(-?[\d.]+) dBFS", log)[-1])
    # Nothing limits on air (liquidsoap's limiter lets peaks through): gain stops before clipping.
    gain = round(min(TARGET_LUFS - float(lufs[-1]), MAX_PEAK - peak), 1)
    threshold = 32768 * 10 ** ((SILENCE_THRESHOLD - gain) / 20)
    first = next((i for i, x in enumerate(pcm) if abs(x) > threshold), 0)
    last = next((i for i in range(len(pcm) - 1, 0, -1) if abs(pcm[i]) > threshold), len(pcm))
    start, end = max(0, first / HZ - .1), min(duration, last / HZ + .1)
    if p.lower().endswith(".opus"):
        start = 0.0  # liquidsoap may click on a cue placed right after silence in Opus
    a, b = int(start * HZ), int(end * HZ)
    res = {"gain": gain, "lufs": round(float(lufs[-1]) + gain, 1), "start": round(start, 2), "end": round(end, 2),
           "wave": energy(pcm[a:b], 240), "head": peaks(pcm[a:a + EXCERPT * HZ], 110),
           "tail": peaks(pcm[max(a, b - EXCERPT * HZ):b], 110),
           # a damaged mp3 decodes shorter than announced, with a normal return code
           "cut_short": bool(f["d"] and duration < f["d"] - 5)}
    save(cache, res)
    return res


def follows_on(pa, pb):
    """Next track of the same album; a compilation is not a record played from end to end."""
    a, b = Path(pa), Path(pb)
    # guests spread a record over several folders: "Daft Punk/Discovery", "Daft Punk, Romanthony/Discovery"
    album = lambda x: (x.parent.parent.parent, x.parent.parent.name.split(",")[0], x.parent.name)
    na, nb = (re.match(r"(\d+-)?(\d+)", x.name) for x in (a, b))
    return bool(album(a) == album(b) and "/_Compilations/" not in pa and na and nb and na[1] == nb[1] and int(nb[2]) == int(na[2]) + 1)


RECORD_PAUSE = 5  # seconds; a longer silence is not a pause between two tracks


def playback(paths):
    """Gain, start and end of each track in this order. An album played in order keeps the pauses of the record,
    and one volume wherever the sound runs through the join: a step would be heard."""
    res = [{k: analyze(p)[k] for k in ("gain", "start", "end")} for p in paths]
    start = 0
    for i in range(1, len(paths) + 1):
        joined = i < len(paths) and follows_on(paths[i - 1], paths[i])
        if joined:
            x, y, length = analyze(paths[i - 1]), analyze(paths[i]), track(paths[i - 1])["d"]
            loud = x["tail"][-1] >= .02, y["head"][0] >= .02
            if not loud[0] and x["end"] < length <= x["end"] + RECORD_PAUSE:
                res[i - 1]["end"] = round(length, 2)
            if y["start"] <= RECORD_PAUSE:
                res[i]["start"] = 0.0
            joined = "/_Full concerts/" in paths[i] or all(loud) and abs(x["gain"] - y["gain"]) <= 3
        if not joined:
            if i - start > 1:
                run = [analyze(p) for p in paths[start:i]]
                length = sum(a["end"] - a["start"] for a in run)
                loudness = 10 * math.log10(sum((a["end"] - a["start"]) * 10 ** ((a["lufs"] - a["gain"]) / 10) for a in run) / length)
                # The whole record at the target. Its loudest track then exceeds its own gain: some mp3 peak at +2.5 dB, so never above -3.5.
                low = min(a["gain"] for a in run)
                for r in res[start:i]:
                    r["gain"] = round(max(low, min(TARGET_LUFS - loudness, -3.5)), 1)
            start = i
    return res


def transition(pa, pb):
    a, b = playback([pa, pb])
    start_at = max(a["start"], a["end"] - EXCERPT)
    prep = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
    r = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
         "-ss", str(start_at), "-t", str(a["end"] - start_at), "-i", str(audio_file(pa)),
         "-ss", str(b["start"]), "-t", str(EXCERPT), "-i", str(audio_file(pb)),
         "-filter_complex",
         f"[0:a:0]{prep},volume={a['gain']}dB[a];[1:a:0]{prep},volume={b['gain']}dB[b];"
         "[a][b]concat=n=2:v=0:a=1[o]",
         "-map", "[o]", "-c:a", "libmp3lame", "-b:a", "192k", "-f", "mp3", "-"], capture_output=True)
    if r.returncode or not r.stdout:
        raise StudioError("Cannot prepare this transition.")
    return r.stdout


def playable_file(p):
    """The file as is, except WMA which browsers cannot play."""
    f = track(p)
    if not p.lower().endswith(".wma"):
        return audio_file(p)
    output = DATA / "ecoute" / (hashlib.sha1(f"{p}|{f['m']}".encode()).hexdigest() + ".mp3")
    if not output.exists():
        output.parent.mkdir(parents=True, exist_ok=True)
        tmp = output.with_suffix(f".{threading.get_ident()}.tmp")
        r = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(audio_file(p)), "-map", "0:a:0",
                            "-b:a", "192k", "-f", "mp3", str(tmp)])
        if r.returncode:
            raise StudioError("Cannot play this track.")
        tmp.replace(output)
    return output


# --- Covers and colors

GREEN = "#37c6b0"
_mb = threading.Lock()


def download(url):
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "radio-diy/1.0"}), timeout=25) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (400, 404):
                return None
            if e.code != 503 or attempt == 3:
                raise
            time.sleep(2 + 2 * attempt)


def embedded_image(m):
    import mutagen.flac
    tags = m.tags or {}
    if getattr(m, "pictures", None):
        return m.pictures[0].data
    for k in tags.keys():
        if str(k).startswith("APIC"):
            return tags[k].data
    if "covr" in tags:
        return bytes(tags["covr"][0])
    if "metadata_block_picture" in tags:
        return mutagen.flac.Picture(base64.b64decode(tags["metadata_block_picture"][0])).data


def online_image(f, m):
    text = lambda v: str(getattr(v, "text", [v[0] if isinstance(v, list) else v])[0])
    ids = {}
    for k, v in (m.tags or {}).items():
        k = str(k).lower().replace(" ", "").replace("_", "")
        for kind, name in (("release-group", "releasegroupid"), ("release", "albumid")):
            if "musicbrainz" in k and k.endswith(name):
                ids[kind] = v[0].decode() if isinstance(v, list) and isinstance(v[0], bytes) else text(v)
    if not ids:
        album = re.sub(r" \(\d{4}\)$| \[.*?\]", "", f["al"])
        q = quote(f'artist:"{Path(f["p"]).parts[1]}" AND releasegroup:"{album}"')
        with _mb:  # MusicBrainz: one request per second
            time.sleep(1.1)
            r = json.loads(download(f"https://musicbrainz.org/ws/2/release-group?fmt=json&limit=1&query={q}") or "{}")
        if (g := r.get("release-groups")) and int(g[0].get("score", 0)) >= 90:
            ids["release-group"] = g[0]["id"]
    for kind in ("release", "release-group"):
        if kind in ids and (d := download(f"https://coverartarchive.org/{kind}/{ids[kind]}/front-500")):
            return d


def luminance(rgb):
    r, g, b = ((c / 255 / 12.92 if c <= 10 else ((c / 255 + .055) / 1.055) ** 2.4) for c in rgb)
    return .2126 * r + .7152 * g + .0722 * b


def colors(im):
    """The cover's most striking hue, brightened (never brown), and the most readable ink on it."""
    p = im.convert("RGB").resize((80, 80)).quantize(12)
    pal = p.getpalette()
    tones = [(n, colorsys.rgb_to_hsv(*(c / 255 for c in pal[i * 3:i * 3 + 3]))) for n, i in p.getcolors()]
    n, (t, s, v) = max(tones, key=lambda x: x[0] ** .4 * x[1][1] ** 1.5 * x[1][2])
    if s * v < .2:  # black and white cover
        light = sum(n * v for n, (_, _, v) in tones) / 6400 > .5
        rgb = (240, 240, 236) if light else (17, 17, 17)
    else:
        rgb = tuple(round(c * 255) for c in colorsys.hsv_to_rgb(t, min(1, max(s, .68)), max(v, .93)))
    return "#%02x%02x%02x" % rgb, "#111111" if luminance(rgb) > .18 else "#ffffff"


def cover(p):
    """{"image": name or "", "background", "ink"}. A network failure is not cached: we will retry."""
    import mutagen
    from PIL import Image
    f = track(p)
    key = hashlib.sha1(str(Path(p).parent).encode()).hexdigest()[:16]
    # a mixed folder has no cover of its own: its tracks may each have one
    if j := load(f"covers/{hashlib.sha1(p.encode()).hexdigest()[:16]}.json", None) or load(f"covers/{key}.json", None):
        return j
    blank = {"image": "", "background": GREEN, "ink": "#111111"}
    try:
        m = mutagen.File(audio_file(p))
        d = embedded_image(m) or online_image(f, m)
        if not d:
            save(f"covers/{key}.json", blank)
            return blank
        im = Image.open(io.BytesIO(d)).convert("RGB")
    except Exception as e:
        print(f"  no cover for now: {f['a']}, {f['t']} ({e})", file=sys.stderr)
        return blank
    im.thumbnail((500, 500))
    background, ink = colors(im)
    j = {"image": f"{key}.webp", "background": background, "ink": ink}
    (DATA / "covers").mkdir(parents=True, exist_ok=True)
    im.save(DATA / "covers" / j["image"], quality=78)
    save(f"covers/{key}.json", j)
    return j


# --- Publishing

def track_key(p):
    """Names a track in the radio's public state, without showing its path."""
    return hashlib.sha1(p.encode()).hexdigest()[:12]


def waveform(a):
    """The waveform as 120 characters, one per bar."""
    return "".join("0123456789abcdefghijklmnopqrstuvwxyz"[round(max(a["wave"][i:i + 2]) * 35)] for i in range(0, len(a["wave"]), 2))


def annotate(p, by, name, extra, play):
    f, a, j = track(p), analyze(p) | play, cover(p)
    q = lambda s: re.sub(r"[\x00-\x1f]", " ", s).replace("\\", "\\\\").replace('"', '\\"')
    fields = {"liq_amplify": f"{a['gain']} dB", "liq_cue_in": a["start"], "liq_cue_out": a["end"],
              "artist": f["a"], "title": f["t"], "track_id": track_key(p), "cover": j["image"], "background": j["background"], "ink": j["ink"], "by": by, "set": name,
              "seconds": round(a["end"] - a["start"], 1),
              "wave": waveform(a), **extra}
    return "annotate:" + ",".join(f'{k}="{q(str(v))}"' for k, v in fields.items()) + f":/music/{p}"


def prepare(paths, by, name="", extra={}):
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(analyze, paths))
        return list(ex.map(lambda p, x: annotate(p, by, name if isinstance(name, str) else name.get(p, ""), extra, x), paths, playback(paths)))


def prepare_queue(paths):
    """the owner's queue. Three tracks in a row in the order of one of the DJ's sets: they added that set, the page names it."""
    names = {}
    for s in reserve_sets():
        follows, run = set(zip(s["set"], s["set"][1:])), []
        for p, after in zip(paths, [*paths[1:], None]):
            run.append(p)
            if (p, after) not in follows:
                if len(run) >= 3:
                    names |= dict.fromkeys(run, unnumbered(s["name"]))
                run = []
    return prepare(paths, "owner", names)


def parse_list(text):
    return [l.strip() for l in text.splitlines() if l.strip() and not l.startswith("#")]


SOURCE = DATA  # where to read sets: an upload is checked aside before replacing the studio's


def reserve_sets():
    """The resident DJ's sets, without the tracks the owner removed. The file name gives the running order."""
    removed = set(load("removed.json", []))
    return [{"name": f.stem, "set": [p for p in parse_list(f.read_text()) if p not in removed]} for f in sorted((SOURCE / "reserve").glob("*.txt"))]


def is_mix(paths):
    """Neither an album or a concert, nor one artist: same rule as shelfOf in studio.html."""
    most = lambda key: max(Counter(map(key, paths)).values(), default=0) / max(1, len(paths))
    return most(lambda p: p.rsplit("/", 1)[0]) < .9 and most(lambda p: re.split(r" feat| ft\.|,| & | \+ ", track(p)["a"].lower())[0]) < .8


def rotation():
    """The sets played between slots. An album, a concert or a single artist only plays in a slot or from the owner's queue."""
    sets = reserve_sets()
    return [s for s in sets if s["set"] and is_mix(s["set"])] or sets  # never silent


def in_turn(name, paths):
    """A mix plays in the DJ's order the first time, then in another one each time. Its first and last tracks never move."""
    turn = load("turns.json", {}).get("turns", {}).get(name, 0)
    if not turn or len(paths) < 5 or not is_mix(paths):
        return paths
    pool, out = paths[1:-1], paths[:1]
    random.Random(f"{name}{turn}").shuffle(pool)
    while pool:
        last = {track(p)["a"]: i for i, p in enumerate(out)}
        out.append(min(pool, key=lambda p: last.get(track(p)["a"], -1)))
        pool.remove(out[-1])
    return out + paths[-1:]


def turn_sets():
    """The set that was on air is over: its next order is sent now, while another one plays."""
    now = next((x["set"] for x in (on_air() or {}).get("played", []) if x["by"] == "dj"), "")
    state = load("turns.json", None) or {"on": "", "turns": {x["set"]: 1 for x in load("history.json", []) if x["by"] == "dj" and x["set"] != now}}
    if not now or now == state["on"]:
        return
    if state["on"]:
        state["turns"][state["on"]] = state["turns"].get(state["on"], 0) + 1
    save("turns.json", state | {"on": now})
    send("dj", prepare_reserve())


def prepare_reserve():
    lines = [l for s in rotation() for l in prepare(in_turn(unnumbered(s["name"]), s["set"]), "dj", re.sub(r"^\d+ ", "", s["name"]))]
    if not lines:
        raise StudioError("The 🤖 DJ has no sets yet.")
    if duplicates := {l for l in lines if lines.count(l) > 1}:
        raise StudioError(f"Track twice in a set: {re.search('title=.(.*?).,track_id=', duplicates.pop())[1]}")
    return lines


def remove(paths, out):
    """Tracks the radio must never play. The files stay, so does their line in the sets: out=False brings them back."""
    before = load("removed.json", [])
    in_sets = {p for f in (DATA / "reserve").glob("*.txt") for p in parse_list(f.read_text())}
    save("removed.json", sorted({*before, *paths} if out else {*before} - {*paths}))
    if in_sets & {*paths}:
        try:
            send("dj", prepare_reserve())
        except BaseException:
            save("removed.json", before)
            raise


def people():
    """Personal playlists: one folder per person, one set per file. Each token never changes."""
    tokens = load("people.json", {})
    everyone = {d.name: [{"name": re.sub(r"^\d+ ", "", f.stem), "set": parse_list(f.read_text())} for f in sorted(d.glob("*.txt"))]
            for d in sorted((SOURCE / "personal").glob("*/"))}
    for who, sets in everyone.items():
        # The page finds its place by track and set: a track may sit in several sets, once in each.
        for s in sets:
            if duplicate := next((p for p in s["set"] if s["set"].count(p) > 1), None):
                raise StudioError(f"Track twice for {who}, in “{s['name']}”: {duplicate}")
        tokens.setdefault(who, secrets.token_hex(16))
    save("people.json", tokens)
    return {q: (tokens[q], s) for q, s in everyone.items() if any(x["set"] for x in s)}


SET_NAME = r"\d{2,3} [^/\\\x00-\x1f\x7f]{1,60}"
_personal = threading.Lock()


def first_name(who):
    return who.title()


def personal_sets():
    """For the studio only: the links are secret."""
    tokens = load("people.json", {})
    return [{"name": d.name, "first_name": first_name(d.name), "link": f"{SITE}/#me={tokens[d.name]}" if d.name in tokens else "",
             "sets": [{"name": f.stem, "set": parse_list(f.read_text())} for f in files]}
            for d in sorted((DATA / "personal").glob("*/")) if (files := sorted(d.glob("*.txt")))]


def change_personal(action, who, name, paths=(), new=""):
    """Save, rename or delete one set of a person, then publish. A failed publication leaves everything as it was."""
    if not re.fullmatch(r"[^\W\d_]+(-[^\W\d_]+)*", who) or who != who.lower() or len(who) > 30:
        raise StudioError("This first name will not do: letters, and a dash if needed.")
    wanted = f"{name.split(' ', 1)[0]} {new}" if action == "rename" else name
    # On the received text, before any path: "01 a/../../x" would leave the folder.
    if not (re.fullmatch(SET_NAME, name) and re.fullmatch(SET_NAME, wanted)):
        raise StudioError("This set name will not do.")
    d = DATA / "personal" / who
    f = d / f"{name}.txt"
    title = lambda n: n.split(" ", 1)[-1].casefold()
    with _personal:
        before = {x: x.read_text() for x in d.glob("*.txt")}
        target = d / f"{wanted}.txt"
        if (action == "create") == (f in before):
            raise StudioError("This set already exists. Reload the page to see it." if f in before else "This set no longer exists. Reload the page.")
        if action in ("create", "rename") and title(target.stem) in [title(x.stem) for x in before if x != f]:
            raise StudioError(f"{first_name(who)} already has a set with this name.")
        if action == "delete" and len(before) == 1:
            raise StudioError("It is their last set: without it, their link would stop working.")
        if action in ("create", "save") and not paths:
            raise StudioError("Keep at least one track in this set.")
        try:
            if action == "rename":
                f.rename(target)
            elif action == "delete":
                f.unlink()
            else:
                d.mkdir(parents=True, exist_ok=True)
                f.write_text("\n".join(paths) + "\n")
            send_people(quiet=True)
        except BaseException:
            for x in d.glob("*.txt"):
                x.unlink()
            for x, text in before.items():
                x.write_text(text)
            raise
        if action == "delete":
            kept = DATA / "personal-removed" / who
            kept.mkdir(parents=True, exist_ok=True)
            (kept / f"{name} {int(time.time())}.txt").write_text(before[f])


def send_people(dry_run=False, quiet=False):
    everyone = people()
    if not everyone:
        raise StudioError("No personal playlist in data/personal/.")
    paths = list(dict.fromkeys(p for _, sets in everyone.values() for s in sets for p in s["set"]))
    lines = prepare(paths, "dj")
    if not dry_run:
        send("personal", lines)
        push("people", archive({f"{token}.json": json.dumps({"first_name": first_name(who), "sets": [
            {"name": s["name"], "tracks": [public_entry(p) for p in s["set"]]} for s in sets if s["set"]]}, ensure_ascii=False).encode()
            for who, (token, sets) in everyone.items()}))
    for who, (token, sets) in {} if quiet else everyone.items():
        print(f"{who} : {sum(len(s['set']) for s in sets)} tracks, {SITE}/#me={token}")
    return lines


def memory(token):
    """What a person's page remembered, or {} if they never came. Written by the page: trust nothing in it."""
    try:
        if MEMORY:
            m = json.loads(Path(MEMORY, f"{token}.json").read_text())
        else:
            with urllib.request.urlopen(urllib.request.Request(f"{SITE}/memory.json", headers={"X-Me": token}), timeout=10) as r:
                m = json.load(r)
        return m if isinstance(m, dict) else {}
    except ValueError:
        return {}
    except FileNotFoundError:
        return {}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {}
        raise StudioError("The radio does not answer, the hearts already collected are kept.")
    except OSError:
        raise StudioError("The radio does not answer, the hearts already collected are kept.")


def known_listeners():
    """(name, token) of each person, then of devices without a personal link."""
    # ponytail: everything is reread on each collection, cache by date beyond a few thousand devices
    anonymous = Path(MEMORY, "anonymous").glob("*.json") if MEMORY else []
    return [*load("people.json", {}).items(), *(("a listener", f"anonymous/{f.stem}") for f in anonymous)]


def wishes():
    """What listeners would like to hear, over 14 days, newest first."""
    r, t = [], time.time()
    clean = lambda s, n: " ".join(str(s).split())[:n]
    for who, token in known_listeners():
        try:
            for text, when, first_name in memory(token).get("requests", [])[-10:]:
                when = min(t, int(when))
                if clean(text, 120) and when > t - 14 * 86400:
                    r.append({"text": clean(text, 120), "person": clean(first_name, 30) or who if token.startswith("anonymous/") else who, "when": when})
        except (ValueError, TypeError, AttributeError, OverflowError, OSError, RecursionError):
            print(f"Unreadable requests for {who}, ignored.", file=sys.stderr)
    return sorted(r, key=lambda d: -d["when"])[:20]


def hearts():
    """Collects everyone's hearts into data/hearts.jsonl."""
    paths, lines, t = {track_key(p): p for p in index()}, [], time.time()
    for who, token in known_listeners():
        try:
            lines += [{"path": paths[c], "person": who, "date": time.strftime("%Y-%m-%d %H:%M", time.localtime(min(t, int(when))))}
                       for c, (liked, when) in memory(token).get("hearts", {}).items() if liked and c in paths]
        except (ValueError, TypeError, AttributeError, OverflowError, OSError, RecursionError):
            print(f"Unreadable memory for {who}, ignored.", file=sys.stderr)
    lines.sort(key=lambda l: l["date"])
    (DATA / "hearts.jsonl").write_text("".join(json.dumps(l, ensure_ascii=False) + "\n" for l in lines))
    return lines


def dashboard(names=False):
    """The dashboard. /api/totals has no names: others than the owner may open it. Never who listens to what."""
    def safe(f, default=None):
        try:
            return f()
        except (StudioError, OSError, ValueError, TypeError, KeyError, AttributeError):
            return default
    e, t = on_air(), time.time()
    m = (e or {}).get("now")
    path_of = {track_key(p): p for p in index()}
    def title_of(c):
        f = track(path_of[c])
        return {"title": f["t"], "artist": f["a"]}
    liked = safe(hearts, [])
    counts = {}
    for l in liked:
        counts[l["path"]] = counts.get(l["path"], 0) + 1
    def page_listeners():
        a = json.loads((Path(MEMORY).parent / "listeners.json").read_text())
        return int(a["page"]) if t - a["when"] < 180 else None
    def places():
        a = json.loads((Path(MEMORY).parent / "listeners.json").read_text())
        return [{"country": str(x["country"] or ""), "city": str(x["city"] or ""), "n": int(x["n"]), "here": int(x["here"])} for x in a["places"]]
    def audience():
        """Totals only, computed by the server without the owner: nothing here tells who listens."""
        a, n = json.loads((Path(MEMORY).parent / "audience.json").read_text()), lambda x: None if x is None else int(x)
        return {"since": datetime.fromisoformat(a["since"]).strftime("%Y-%m-%d"), "hours": [int(x) for x in a["hours"]][:24],
                "days": [{"day": datetime.fromisoformat(d["day"]).strftime("%Y-%m-%d")} | {k: int(d[k]) for k in ("seconds", "sessions", "peak")} for d in a["days"]],
                "periods": {p: {k: n(a["periods"][p][k]) for k in ("seconds", "sessions", "listeners", "average", "median")} for p in ("1", "7", "30")},
                "record": {k: n(a["record"][k]) for k in ("n", "at")}}
    def picks():
        """Tracks replayed or heard from a shared link, over 30 days: totals only, no time, no place, no listener."""
        a = json.loads((Path(MEMORY).parent / "picks.json").read_text())
        rows = [title_of(x["key"]) | {k: int(x[k]) for k in ("again", "shared")} for x in a["tracks"] if x["key"] in path_of]
        return {k: [{"title": x["title"], "artist": x["artist"], "n": x[k]} for x in sorted(rows, key=lambda x: -x[k]) if x[k]][:8] for k in ("again", "shared")}
    def stream_listeners():
        with urllib.request.urlopen(STATE.rsplit("/", 1)[0] + "/title.json", timeout=5) as r:
            src = json.load(r)["icestats"].get("source", [])
        return sum(int(x.get("listeners", 0)) for x in (src if isinstance(src, list) else [src]))
    personal = sum(1 for j in load("people.json", {}).values() if t - safe(lambda: memory(j)["here"]["when"], 0) < 60)
    r = [l for s in rotation() for l in s["set"]]
    return {"when": round(t),
            "state": "down" if not e else "live" if m and m.get("live") else "silence" if not m or t > m["start"] + (m.get("seconds") or 0) + 90 else "ok",
            "now": m and {k: m.get(k) for k in ("title", "artist", "cover", "background", "ink", "start", "seconds", "by", "set")},
            "upcoming": [title_of(x["track_id"]) | {"by": x["by"]} for x in (e or {}).get("upcoming", [])[:3] if x["track_id"] in path_of],
            "listeners": {"page": safe(page_listeners), "players": safe(stream_listeners), "personal": personal},
            "hearts": [title_of(track_key(l["path"])) | ({"person": l["person"]} if names else {}) | {"date": l["date"]} for l in liked[::-1][:8]],
            "liked": [title_of(track_key(p)) | {"n": n} for p, n in sorted(counts.items(), key=lambda x: -x[1])[:5]],
            **({"requests": safe(wishes, []), "places": safe(places), "audience": safe(audience), "picks": safe(picks)} if names else {}),
            "file": (e or {}).get("queued") or 0,
            "reserve": {"tracks": len(r), "seconds": round(sum(track(p)["d"] for p in r if p in index()))},
            "library": len(index()),
            "free_gb": round(shutil.disk_usage(ROOT).free / 1e9)}


# --- Between the laptop and the online studio

def fingerprint(d):
    h = hashlib.sha1()
    for f in sorted(d.rglob("*.txt")):
        h.update(f"{f.relative_to(d).as_posix()}\0".encode() + f.read_bytes() + b"\0")
    return h.hexdigest()


def pack(d):
    return archive({f.relative_to(d).as_posix(): f.read_bytes() for f in sorted(d.rglob("*.txt"))})


def put(kind, seen, dry_run):
    """Server side: takes a folder of sets, checks it, then swaps it in for the old one and sends it."""
    global SOURCE
    current = DATA / kind
    with tempfile.TemporaryDirectory(dir=DATA) as t:
        with tarfile.open(fileobj=io.BytesIO(sys.stdin.buffer.read())) as a:
            a.extractall(Path(t, kind), filter="data")
        new = fingerprint(Path(t, kind))
        if current.exists() and fingerprint(current) not in (seen, new):
            raise StudioError("The sets have changed in the online studio. Run ./studio.py pull, make your changes again, then retry.")
        SOURCE = Path(t)
        if kind == "reserve":
            lines = prepare_reserve()
        else:
            lines = send_people(dry_run=True)
        if dry_run:
            return lines
        old = Path(t, "old")
        if current.exists():
            current.rename(old)
        Path(t, kind).rename(current)
        SOURCE = DATA
        try:
            send("dj", lines) if kind == "reserve" else send_people(quiet=True)
        except BaseException:
            current.rename(Path(t, kind))
            if old.exists():
                old.rename(current)
            raise
    return lines


def run_remote(args, stdin_data=b""):
    # ssh joins the arguments back into one command line: quote them
    r = subprocess.run([*REMOTE, *(shlex.quote(a) if REMOTE[0] == "ssh" else a for a in args)], input=stdin_data, stdout=subprocess.PIPE, timeout=3600)
    if r.returncode:
        sys.exit(r.returncode)
    return r.stdout


def forward(a):
    """Laptop side: the online studio does the work."""
    seen_sets = load("vus.json", {})
    if a.cmd == "index":
        build_index(a.playlist)
        run_remote(["receive-index"], gzip.compress((DATA / "index.json").read_bytes()))
    elif a.cmd == "genres":
        g = check_genres(load("genres.json", {}) | {"labels": load("labels.json", {}), "videos": load("sources-youtube.json", {}), "corrections": load("corrections.json", {})})
        if lost := g["corrections"].keys() - index().keys():
            raise StudioError("corrections.json: not in the library: " + ", ".join(sorted(lost)))
        run_remote(["receive-genres"], json.dumps(g, ensure_ascii=False).encode())
        print(f"Genres sent: {len(g['artists'])} artists")
    elif a.cmd == "queue":
        text = sys.stdin.read() if a.playlist == "-" else Path(a.playlist).read_text()
        sys.stdout.buffer.write(run_remote(["queue", "-", *["--dry-run"] * a.dry_run, *[f"--{a.where}"] * bool(a.where)], text.encode()))
    elif a.cmd == "events":
        sys.stdout.buffer.write(run_remote(["events", *filter(None, [a.id])]))
    elif a.cmd == "event":
        text = sys.stdin.read() if a.playlist == "-" else Path(a.playlist).read_text()
        sys.stdout.buffer.write(run_remote(["event", a.id, "-", *["--date", a.date] * bool(a.date)], text.encode()))
    elif a.cmd == "note":
        sys.stdout.buffer.write(run_remote(["note", a.id, "-", *["--date", a.date] * bool(a.date)], (sys.stdin.read() if a.text == "-" else a.text).encode()))
    elif a.cmd in ("sets", "personal"):
        kind = "reserve" if a.cmd == "sets" else "personal"
        d = DATA / kind
        sys.stdout.buffer.write(run_remote(["put", kind, "--seen", seen_sets.get(kind, "-"), *["--dry-run"] * a.dry_run], pack(d)))
        if not a.dry_run:
            save("vus.json", seen_sets | {kind: fingerprint(d)})
    elif a.cmd == "hearts":
        (DATA / "hearts.jsonl").write_bytes(d := run_remote(["hearts", "--raw"]))
        print(f"{d.count(b'\n')} hearts in data/hearts.jsonl")
    elif a.cmd == "pull":
        for kind in "reserve", "personal":
            d, backup = DATA / kind, DATA / "before-pull" / kind
            with tarfile.open(fileobj=io.BytesIO(run_remote(["give", kind]))) as t, tempfile.TemporaryDirectory(dir=DATA) as fresh:
                t.extractall(Path(fresh, kind), filter="data")
                Path(fresh, kind).mkdir(exist_ok=True)
                if d.exists():
                    shutil.rmtree(backup, ignore_errors=True)
                    backup.parent.mkdir(exist_ok=True)
                    d.rename(backup)
                Path(fresh, kind).rename(d)
            seen_sets[kind] = fingerprint(d)
        save("vus.json", seen_sets)
        print("Sets fetched from the online studio. The old ones are in data/before-pull/.")


def slug(p):
    """The track's short, permanent name in shared links: "midnight-train"."""
    slugs, c, f = load("links.json", {}), track_key(p), track(p)
    if c not in slugs:
        slugify = lambda t: re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFD", t.replace("œ", "oe").replace("’", "")).encode("ascii", "ignore").decode().lower()).strip("-")[:60].strip("-")
        taken = set(slugs.values()) | {"healthz", "admin", "programme", ""}
        # twelve hex digits already denote a key
        candidates = [slugify(f["t"]), slugify(f"{f['t']} {f['a']}"), f"{slugify(f['t'])}-{c[:6]}"]
        slugs[c] = next(e for e in candidates if e not in taken and not re.fullmatch(r"[0-9a-f]{12}", e))
        save("links.json", slugs)
    return slugs[c]


def public_entry(p):
    f, a, j, l = track(p), analyze(p), cover(p), slug(p)
    return {"track_id": track_key(p), "link": l, "title": f["t"], "artist": f["a"], "album": f.get("album", ""), "year": f.get("year", 0), "seconds": round(a["end"] - a["start"], 1), "start": a["start"],
             "gain": a["gain"], "cover": j["image"], "background": j["background"], "ink": j["ink"], "wave": waveform(a), "sound": track_key(p) + Path(p).suffix.lower()}


def track_page_files(p, tags_of, videos):
    """Files served for a shared link: the entry read by the page, and the messaging-app preview."""
    f, j, l, entry, site = track(p), cover(p), slug(p), public_entry(p), "http://localhost:8080"
    entry |= {"tags": tags_of(f)} | video_of(p, videos)  # not in public_entry: a personal playlist would keep old ones
    title = html.escape(f"{f['t']}, {f['a']}")
    image = f"{site}/covers/{Path(j['image']).stem}.jpg" if j["image"] else f"{site}/share.jpg"
    og = {"og:site_name": "Radio DIY", "og:type": "music.song", "og:locale": "en_US", "og:title": title, "og:description": "Listen on Radio DIY",
          "og:url": f"{site}/{l}", "og:image": image, "og:image:type": "image/jpeg", "og:image:alt": f"Cover of {title}" if j["image"] else "Radio DIY"}
    metas = "".join(f'<meta property="{k}" content="{v}">' for k, v in og.items()) + '<meta name="twitter:card" content="summary">'
    text = json.dumps(entry, ensure_ascii=False).encode()
    return {f"{entry['track_id']}.json": text, f"{l}.json": text, f"{l}.og": metas.encode()}


def archive(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as t:
        for name, d in files.items():
            i = tarfile.TarInfo(name)
            i.size = len(d)
            t.addfile(i, io.BytesIO(d))
    return buffer.getvalue()


def push(kind, data):
    r = subprocess.run([*PUBLISH, kind], input=data, capture_output=True, timeout=1800)
    if r.returncode == 127:
        raise StudioError("The radio is not ready to receive a list yet. Yours is kept here.")
    if r.returncode:
        detail = r.stderr.decode(errors="replace").strip().splitlines()[-1:]
        raise StudioError("The radio did not take the changes, it goes on as before. " + " ".join(detail))
    return r.stdout.decode()


REST_DAYS = 3


def resume_reserve(lines):
    """The reserve loops: restart it after its last played track still there, or the radio would go back to the first."""
    played = [*(on_air() or {}).get("played", []), *reversed(load("history.json", []))]
    field = lambda l, c: (re.search(rf'[:,]{c}="((?:[^"\\]|\\.)*)"', l) or [0, ""])[1].replace('\\"', '"')
    at = {(field(l, "track_id"), field(l, "set")): k for k, l in enumerate(lines)}
    by_key, names = {c: k for (c, _), k in reversed(at.items())}, {n for _, n in at}
    aside = {unnumbered(s["name"]) for s in reserve_sets()} - names
    # a renamed set is found again by its track
    places = (at.get((x["track_id"], x.get("set")), -1) if x.get("set") in names else by_key.get(x["track_id"], -1) for x in played if x["by"] == "dj" and x.get("set") not in aside)
    i = next((k for k in places if k >= 0), -1)
    # what was on air lately, in a slot or in the owner's queue too, waits behind the rest; the longest unheard first
    heard = {}
    for x in played:
        if x.get("start", 0) > time.time() - REST_DAYS * 86400:
            heard[x["track_id"]] = max(x["start"], heard.get(x["track_id"], 0))
    return sorted(lines[i + 1:] + lines[:i + 1], key=lambda l: heard.get(field(l, "track_id"), 0))


def send_pages(paths):
    """Covers and entries, only those the radio does not have yet."""
    from PIL import Image
    sent = load("envoyes.json", {})
    covers, pages, fresh_entries, tags_of, videos = {}, {}, {}, tagger(), load("genres.json", {}).get("videos", {})
    for p in paths:
        if (image := cover(p)["image"]) and image not in sent and image not in fresh_entries:
            im = Image.open(DATA / "covers" / image)
            im.save(t := io.BytesIO(), "JPEG", quality=80)
            covers |= {image: (DATA / "covers" / image).read_bytes(), f"{Path(image).stem}.jpg": t.getvalue()}
            fresh_entries[image] = 1
        page_files = track_page_files(p, tags_of, videos)
        if sent.get(track_key(p)) != (h := hashlib.sha1(b"".join(page_files.values())).hexdigest()):
            pages |= page_files
            fresh_entries[track_key(p)] = h
    for name, files in ("covers", covers), ("tracks", pages):
        if files:
            push(name, archive(files))
    save("envoyes.json", sent | fresh_entries)


def refresh_pages(paths):
    sent = load("envoyes.json", {})
    send_pages([p for p in paths if track_key(p) in sent])


def send(kind, lines):
    send_pages(l.rsplit(":/music/", 1)[1] for l in lines)
    if kind == "dj":
        lines = resume_reserve(lines)
    push(kind, ("\n".join(["#EXTM3U", *lines]) + "\n").encode())


def extend_queue(paths, where):
    """Adds to what is left of the owner's queue. Their draft follows, with the changes not sent yet."""
    lines = prepare_queue(paths)
    send_pages(l.rsplit(":/music/", 1)[1] for l in lines)
    queue = push(f"file-{where}", ("\n".join(["#EXTM3U", *lines]) + "\n").encode()).splitlines()
    d = load("draft.json", {"set": [], "base": []})
    kept = [p for p in d["set"] if p in queue or p not in d["base"]]
    if d["set"] == d["base"]:
        draft = queue
    elif where == "prepend":
        draft = paths + [p for p in kept if p not in paths]
    else:
        draft = kept + [p for p in paths if p not in kept]
    save("draft.json", {"set": draft, "base": queue})
    return len(queue)


def announce(text, minutes):
    """The banner on the public page. minutes=0: until it is removed; empty text removes it."""
    text = " ".join(str(text).split())
    if len(text) > 200:
        raise StudioError("This banner is too long: 200 characters at most.")
    if type(minutes) is not int or not 0 <= minutes <= 7 * 1440:
        raise StudioError("This length will not do.")
    t = int(time.time())
    a = {"text": text, "at": t, "until": minutes and t + minutes * 60} if text else {}
    push("announcement", json.dumps(a, ensure_ascii=False).encode())
    save("announcement.json", a)
    return a


def skip(key):
    """Cut the track on air short. The key is the one the person saw: if the radio has moved on, nothing happens."""
    m = (on_air() or {}).get("now") or {}
    if m.get("live"):
        raise StudioError("Someone is live: there is no track to skip.")
    if not key or m.get("track_id") != key:
        raise StudioError("This track is already over.")
    push("skip", key.encode())


def announcement():
    a = load("announcement.json", {})
    return {} if a.get("until") and a["until"] < time.time() else a


# --- Schedule

SCHEDULED_DAYS = 8  # what the radio holds in advance: it plays its slots even if the studio is down
PUBLIC_DAYS = 30
_schedule = threading.RLock()


def week_of(t):
    d = datetime.fromtimestamp(t).date()
    return (d - timedelta(days=d.weekday())).isoformat()


def slot_list(e, t):
    """(its week, tracks) of the list for that time. A weekly slot has one per week; a week without its own plays the previous one again."""
    w = max((w for w in e.get("lists", {}) if w <= week_of(t)), default=None)
    if e.get("sets") and e["weekly"] and w != week_of(t):
        return None, []
    return w, e["lists"][w] if w else e["tracks"]


def slot_tracks(e, t):
    removed = set(load("removed.json", []))
    return [p for p in slot_list(e, t)[1] if p not in removed and p in index()]


def slot_length(e, t):
    """Without an end time, the slot lasts as long as its tracks. Until it has some: two hours when the DJ fills it, else one."""
    if not e["to"]:
        return timedelta(seconds=min(86400, round(sum(track(p)["d"] for p in slot_tracks(e, t)))) or (7200 if e["weekly"] or e.get("sets") else 3600))
    length = datetime.fromisoformat(f"{e['date']} {e['to']}") - datetime.fromisoformat(f"{e['date']} {e['from']}")
    return length if length > timedelta(0) else length + timedelta(days=1)


def occurrences(e, start, end):
    """(from, to, rank) of each time the slot is on air between two instants, in local time. The rank counts the weeks its list has served."""
    day, r = datetime.fromisoformat(f"{e['date']} {e['from']}"), []
    for k in range(5000 if e["weekly"] else 1):
        at = day + timedelta(weeks=k)
        a = at.timestamp()
        if a >= end:
            break
        if a < start - 2 * 86400:
            continue
        b = (at + slot_length(e, a)).timestamp()
        if b > start:
            w = slot_list(e, a)[0]
            r.append((int(a), int(b), (datetime.fromisoformat(week_of(a)) - datetime.fromisoformat(w)).days // 7 if w else k))
    return r


def slots():
    entries = load("schedule.json", [])
    for e in entries:
        if e["weekly"] and "lists" not in e:  # written before lists had a date
            t = time.time()
            e |= {"lists": {week_of(occurrences(e, t, t + 400 * 86400)[0][0]): e["tracks"]} if e["tracks"] else {}, "tracks": []}
            save("schedule.json", entries)
    return entries


unnumbered = lambda name: re.sub(r"^\d+ ", "", name)


def arrange(names, seconds, seed, used=()):
    """Picks in the sets in turn, a few tracks at a time, the same artist as far apart as possible, tracks of the other weeks last."""
    rng, chosen, total = random.Random(seed), [], 0
    pools = [rng.sample(l, len(l)) for s in reserve_sets() if unnumbered(s["name"]) in names and (l := [p for p in s["set"] if p in index()])]
    rng.shuffle(pools)
    while total < seconds and pools:
        for pool in pools:
            for _ in range(rng.randint(2, 4)):
                pool[:] = [p for p in pool if p not in chosen]
                if not pool or total >= seconds:
                    break
                last = {track(p)["a"]: i for i, p in enumerate(chosen)}
                chosen.append(min(pool, key=lambda p: (p in used, last.get(track(p)["a"], -1))))
                total += track(chosen[-1])["d"]
        pools = [p for p in pools if p]
    return chosen


def fill_from_sets(entries):
    """Where the DJ picks in chosen sets: the list is written down a week ahead, so that it stays the same and the owner can change it."""
    t, done = time.time(), False
    for e in entries:
        for a, b, _ in occurrences(e, t, t + SCHEDULED_DAYS * 86400) if e.get("sets") else []:
            if slot_list(e, a)[1]:
                continue
            w = week_of(a) if e["weekly"] else ""
            if l := arrange(e["sets"], b - a, e["id"] + week_of(a), {p for l in e.get("lists", {}).values() for p in l}):
                if w:
                    e["lists"][w] = l
                else:
                    e["tracks"] = l
                e["auto"], done = [*e.get("auto", []), w], True
    return done


def ics(entries):
    """The public programme for calendar apps, which come back to read it. A slot keeps its UID when it moves."""
    text = lambda s: re.sub(r"([\\;,])", r"\\\1", s).replace("\n", "\\n")
    stamp = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    host = urlparse(SITE).hostname
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:-//{host}//programme//EN", "METHOD:PUBLISH", "X-WR-CALNAME:Radio DIY", "REFRESH-INTERVAL;VALUE=DURATION:PT1H", "X-PUBLISHED-TTL:PT1H"]
    for e in entries:
        name = e["name"] if "🤖" in e["name"] or not e["dj"] else f"🤖 {e['name']}"
        words = "\n\n".join(filter(None, (e["text"], e["note"], f"To listen: {SITE}/")))
        lines += ["BEGIN:VEVENT", f"UID:{e['id']}@{host}", f"DTSTAMP:{stamp(time.time())}", f"DTSTART:{stamp(e['from'])}", f"DTEND:{stamp(e['to'])}",
                  f"SUMMARY:{text(name)}", f"DESCRIPTION:{text(words)}", f"URL:{SITE}/", "TRANSP:TRANSPARENT", "END:VEVENT"]
    out = b""
    for l in [*lines, "END:VCALENDAR"]:
        # 75 bytes a line at most, never cutting a character
        row = b""
        for c in l:
            if len(row) + len(c.encode()) > 75:
                out, row = out + row + b"\r\n", b" "
            row += c.encode()
        out += row + b"\r\n"
    return out


def sync_schedule(entries=None):
    """Sends the coming slots and the public programme, if they changed."""
    with _schedule:
        stored = entries is None
        entries = slots() if stored else entries
        if fill_from_sets(entries) and stored:
            save("schedule.json", entries)
        t, lines, public = time.time(), [], []
        coming = sorted(((o, e) for e in entries for o in occurrences(e, t, t + PUBLIC_DAYS * 86400)), key=lambda x: x[0])
        for n, ((a, b, k), e) in enumerate(coming):
            tracks = slot_tracks(e, a)
            # an empty weekly slot is still a promise: the DJ fills it, or plays the sets as usual
            if tracks or e["weekly"] or e.get("sets"):
                public.append({"id": f"{e['id']}-{week_of(a)}" if e["weekly"] else e["id"], "name": e["name"], "from": a, "to": b if e["to"] else -(-b // 300) * 300, "open": not e["to"], "weekly": e["weekly"], "dj": bool(e["weekly"] or e.get("sets")),
                               "text": e.get("text", ""), "note": e.get("notes", {}).get(week_of(a), "") if e["weekly"] else ""})
            if tracks and a < t + SCHEDULED_DAYS * 86400:
                extra = {"slot_from": a, "slot_to": b}
                if e["to"]:
                    # each week starts where the previous one stopped
                    total, fit = 0, 0
                    while total < b - a and fit < len(tracks):
                        total, fit = total + track(tracks[fit])["d"], fit + 1
                    i = k * fit % len(tracks)
                    tracks = tracks[i:] + tracks[:i]
                else:
                    # it starts late, after the track on air: leave time for its last tracks
                    extra = {"slot_from": a, "slot_to": min([b + 1800, *(o[0] for o, _ in coming[n + 1:n + 2])]), "slot_once": 1}
                lines += prepare(tracks, "programme", e["name"], extra)
        feed, public = public, json.dumps(public, ensure_ascii=False)
        done, sent = [hashlib.sha1(x.encode()).hexdigest() for x in ("\n".join(lines), public)], load("schedule_sent.json", ["", ""])
        if done[0] != sent[0]:
            send("slots", lines)
            save("schedule_sent.json", [done[0], sent[1]])
        if done[1] != sent[1]:
            push("schedule", public.encode())
            push("calendar", ics(feed))
            save("schedule_sent.json", done)


def set_slot(d):
    """Adds a slot, or changes the given fields of the one that has this id. For a weekly slot, the tracks are those of one week."""
    with _schedule:
        entries = slots()
        old = next((x for x in entries if x["id"] == d.get("id")), None)
        if d.get("id") and not old:
            raise StudioError("This slot no longer exists.")
        e = {"to": "", "weekly": False, "tracks": [], "lists": {}, "sets": [], "auto": []} | (old or {"id": secrets.token_hex(4)})
        e |= {k: d[k] for k in ("name", "date", "from", "to", "weekly", "text", "notes", "sets") if k in d}
        paths = list(dict.fromkeys(track(p)["p"] for p in d["tracks"])) if "tracks" in d else None
        # notes: a word for one week, under its Monday, so that it survives a change of day. Lists too.
        words = lambda x: " ".join(str(x or "").split())
        this_week = week_of(time.time() - 86400)
        e |= {"text": words(e.get("text")), "notes": {w: words(x) for w, x in dict(e.get("notes") or {}).items() if words(x) and this_week <= w}}
        if not all(re.fullmatch(r"\d{4}-\d\d-\d\d", w) for w in e["notes"]) or len(e["notes"]) > 60 or any(len(x) > 300 for x in (e["text"], *e["notes"].values())):
            raise StudioError("These words are too long, 300 characters at most.")
        e |= {"name": words(e["name"]), "weekly": e["weekly"] is True, "sets": list(dict.fromkeys(map(str, e["sets"])))}
        if not re.fullmatch(r"\d{4}-\d\d-\d\d", e["date"]) or not all(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", x) for x in (e["from"], e["to"] or "00:00")):
            raise StudioError("This date or time will not do.")
        if not 1 <= len(e["name"]) <= 40:
            raise StudioError("Give it a name, 40 characters at most.")
        if e["from"] == e["to"]:
            raise StudioError("The end time is the same as the start time.")
        if d.get("sets") and not set(e["sets"]) <= {unnumbered(s["name"]) for s in reserve_sets()}:
            raise StudioError("One of these sets no longer exists. Reload the page to see the current list.")
        t = time.time()
        try:
            first = datetime.fromisoformat(f"{e['date']} {e['from']}").timestamp()
        except ValueError:
            raise StudioError("This date does not exist.")
        if old and any(e[k] != old.get(k, e[k]) for k in ("date", "from", "to", "weekly", "sets")) or paths is not None:
            # what the DJ picked for other hours or from other sets is picked again; a list sent by hand stays
            stale = e["auto"] if paths is None else [w for w in e["auto"] if w == (d.get("week") or "")]
            e |= {"lists": {w: l for w, l in e["lists"].items() if w not in stale}, "tracks": [] if "" in stale else e["tracks"], "auto": [w for w in e["auto"] if w not in stale]}
        coming = occurrences(e, t, first + 86400 if not e["weekly"] else max(t, first) + 8 * 86400)
        if not coming:
            raise StudioError("That time is already past.")
        if first > t + 366 * 86400:
            raise StudioError("That is more than a year away, pick a closer date.")
        next_week = week_of(coming[0][0])
        if e["weekly"]:
            if e["tracks"]:
                e |= {"lists": {next_week: e["tracks"]}, "tracks": []}
            if paths is not None:
                w = d.get("week") or next_week
                if not re.fullmatch(r"\d{4}-\d\d-\d\d", w) or not next_week <= w <= week_of(t + 366 * 86400) or week_of(datetime.fromisoformat(w).timestamp()) != w:
                    raise StudioError("This week will not do.")
                e |= {"lists": {x: l for x, l in e["lists"].items() if x != w} | ({w: paths} if paths else {}), "auto": [x for x in e["auto"] if x != w]}
            served = max((w for w in e["lists"] if w <= this_week), default="")
            e["lists"] = {w: l for w, l in e["lists"].items() if w >= served}
            e["auto"] = [w for w in e["auto"] if w in e["lists"]]
        else:
            if old and old["weekly"]:
                # a single date only shows `text`: the word of its week moves there
                w = next((w for w in (next_week, week_of(find_slot(old["id"])["next"])) if w in e["notes"]), None)
                text = " ".join(filter(None, (e["text"], e["notes"].pop(w, ""))))
                if len(text) > 300:
                    raise StudioError("For a one-off slot, both texts become one, and it is over 300 characters. Shorten one first.")
                e["text"] = text
            e |= {"tracks": paths if paths is not None else e["tracks"] or slot_list(e, coming[0][0])[1], "lists": {}}
        others = [x for x in entries if x["id"] != e["id"]]
        until = max([first, t, *(datetime.fromisoformat(x["date"]).timestamp() for x in others)]) + 15 * 86400
        for x in others:
            if any(a < d and c < b for a, b, _ in occurrences(e, t, until) for c, d, _ in occurrences(x, t, until)):
                raise StudioError(f"“{x['name']}” is already planned at that time.")
        change_schedule([*others, e])


def find_slot(id_):
    if e := next((x for x in schedule() if x["id"] == id_), None):
        return e
    raise StudioError("This slot does not exist: “./studio.py events” lists the codes.")


def slot_date(e, date):
    """The time the slot is on air in the week of that date, the next one by default."""
    try:
        w = date and week_of(datetime.fromisoformat(date).timestamp())
    except ValueError:
        raise StudioError("Write the date like this: 2027-01-07.")
    if not date or not e["weekly"]:
        return e["next"]
    if at := next((a for a, _, _ in occurrences(e, e["next"], e["next"] + 366 * 86400) if week_of(a) == w), None):
        return at
    raise StudioError("This slot does not take place that week.")


def note_slot(id_, text, date=None):
    with _schedule:
        e = find_slot(id_)
        at = slot_date(e, date)
        set_slot({"id": id_} | ({"notes": e.get("notes", {}) | {week_of(at): text}} if e["weekly"] else {"text": text}))
        return at


def fill_slot(id_, tracks, date=None):
    """The resident DJ has a free hand on weekly slots and on those where the owner lets it pick."""
    with _schedule:
        e = find_slot(id_)
        if not e["weekly"] and not e.get("sets"):
            raise StudioError("The tracks of this slot are the owner's: only weekly slots, or those that pick from sets, are filled here.")
        if not tracks:
            raise StudioError("The list is empty.")
        at = slot_date(e, date)
        set_slot({"id": id_, "tracks": tracks} | ({"week": week_of(at)} if e["weekly"] else {}))
        return at


def remove_slot(id_):
    with _schedule:
        change_schedule([e for e in load("schedule.json", []) if e["id"] != id_])


def change_schedule(entries):
    try:
        sync_schedule(entries)
    except BaseException:
        try:
            sync_schedule()  # the first of the two sends may have gone through
        except (StudioError, OSError, subprocess.SubprocessError):
            pass
        raise
    save("schedule.json", entries)


def past_slots():
    """One-off slots already played, latest first: the studio can schedule them again."""
    t = time.time()
    r = [e | {"tracks": slot_tracks(e, o[0][0]), "next": o[0][0], "minutes": round((o[0][1] - o[0][0]) / 60)}
         for e in slots() if not e["weekly"] and (o := occurrences(e, 0, t)) and o[0][1] <= t]
    return sorted(r, key=lambda e: -e["next"])


def schedule():
    """For the studio: past one-off slots are in past_slots."""
    t = time.time()
    playable = lambda l: [p for p in l if p not in removed and p in index()]
    removed = set(load("removed.json", []))
    r = [e | {"tracks": slot_tracks(e, o[0][0]), "lists": {w: playable(l) for w, l in e.get("lists", {}).items()}, "next": o[0][0], "minutes": round((o[0][1] - o[0][0]) / 60)}
         for e in slots() if (o := occurrences(e, t, t + 400 * 86400))]
    return sorted(r, key=lambda e: e["next"])


HISTORY_DAYS = 7
_history = threading.RLock()


def sync_history():
    """The radio only remembers its last 80 tracks: keep a week of them, each with what the page needs to play it alone."""
    with _history:
        aired = load("history.json", [])
        path_of, seen, fresh = {track_key(p): p for p in index()}, {(x["start"], x["track_id"]) for x in aired}, []
        for x in (on_air() or {}).get("played", []):
            if x["live"] or x["resumed"] or x["track_id"] not in path_of or (round(x["start"], 1), x["track_id"]) in seen:
                continue
            e = public_entry(path_of[x["track_id"]])
            fresh.append({"start": round(x["start"], 1), "by": x["by"], "set": x["set"], "cue": e["start"]} | {k: e[k] for k in ("track_id", "title", "artist", "seconds", "gain", "cover", "background", "ink", "sound")})
        if fresh:
            aired = sorted((x for x in [*aired, *fresh] if x["start"] > time.time() - HISTORY_DAYS * 86400), key=lambda x: x["start"])[-2500:]
            push("history", json.dumps(aired, ensure_ascii=False, separators=(",", ":")).encode())
            save("history.json", aired)


def keep_schedule():
    while True:
        try:
            sync_history()
        except Exception as e:
            print(f"Played tracks not sent, trying again in 5 minutes: {e}", file=sys.stderr, flush=True)
        try:
            turn_sets()
        except Exception as e:
            print(f"Order of the sets not sent, trying again at the next set: {e}", file=sys.stderr, flush=True)
        try:
            sync_schedule()
        except Exception as e:
            print(f"Programme not sent, trying again in 5 minutes: {e}", file=sys.stderr, flush=True)
        time.sleep(300)


_on_air = (0, None)


def on_air():
    """What the radio says about itself, or None if it does not answer."""
    global _on_air
    if time.time() - _on_air[0] > 3:
        try:
            with urllib.request.urlopen(STATE, timeout=5) as r:
                e = json.load(r)
            field = lambda l, c: (re.search(rf'[:,]{c}="((?:[^"\\]|\\.)*)"', l) or [0, ""])[1]
            e["upcoming"] = [{"track_id": field(l, "track_id"), "by": field(l, "by"), "set": field(l, "set")} for l in e["upcoming"]]
            e["played"] = [json.loads(x) for x in e["played"]]
            e["now"] = e["played"][0] if e["played"] else None
        except (OSError, ValueError, KeyError):
            e = None
        _on_air = (time.time(), e)
    return _on_air[1]


# --- Page

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, body, type_="application/json", code=200):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", type_)
        if len(body) > 2000 and type_[:4] in ("appl", "text") and "gzip" in self.headers.get("Accept-Encoding", ""):
            body = gzip.compress(body, 5)
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def reply_file(self, f):
        size = f.stat().st_size
        start, end, code = 0, size - 1, 200
        if m := re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", "")):
            start, end, code = int(m[1]), min(int(m[2] or end), end), 206
            if start > end:
                return self.reply({"error": "Out of range"}, code=416)
        self.send_response(code)
        self.send_header("Content-Type", TYPES[f.suffix.lower()])
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with f.open("rb") as stream:
            stream.seek(start)
            remaining = end - start + 1
            while remaining and (chunk := stream.read(min(remaining, 1 << 16))):
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def handle_request(self, method):
        # Host against DNS rebinding; Origin and JSON on POST, or any open site could publish.
        if self.path == "/healthz":
            return self.reply({})
        if ALLOWED:
            # The reverse proxy appends the last address itself. Without it, it is another container:only the totals are served.
            client = self.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
            if not client and method == "GET" and self.path in ("/api/totals", "/api/dashboard"):
                return self.reply(dashboard())
            if client not in ALLOWED:
                return self.reply({"error": "Refused"}, code=403)
        if self.headers.get("Host") not in HOSTS:
            return self.reply({"error": "Refused"}, code=403)
        if method == "POST" and (self.headers.get("Origin") not in ORIGINS or self.headers.get("Content-Type") != "application/json"):
            return self.reply({"error": "Refused"}, code=403)
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            match method, u.path:
                case "GET", "/":
                    self.reply((HERE / "studio.html").read_bytes(), "text/html; charset=utf-8")
                case "GET", "/anton.woff2" | "/anton-ext.woff2":
                    self.reply((HERE / "server/public" / u.path[1:]).read_bytes(), "font/woff2")
                case "GET", "/api/cover":
                    self.reply(cover(q.get("p", "")))
                case "GET", path if re.fullmatch(r"/covers/[0-9a-f]{16}\.webp", path) and (DATA / path[1:]).is_file():
                    self.reply((DATA / path[1:]).read_bytes(), "image/webp")
                case "GET", "/api/index":
                    removed, tags, (genres_of, _), auto, last = set(load("removed.json", [])), load("tags.json", {}), genres(), labeller(), {x["track_id"]: x["start"] for x in load("history.json", [])}
                    self.reply([{k: f[k] for k in ("p", "a", "t", "al", "d")} | {"track_id": track_key(f["p"]), "out": f["p"] in removed, "g": genres_of(f), "auto": auto(f), "tags": tags.get(f["p"], []), "last": last.get(track_key(f["p"]), 0)} for f in index().values()])
                case "GET", "/api/state":
                    self.reply({"draft": load("draft.json", {"set": [], "base": []}),
                                 "on_air": on_air(), "reserve": reserve_sets(), "people": personal_sets(), "announcement": announcement(), "schedule": schedule(), "past": past_slots(), "synonyms": genres()[1], "labels": {n: l["emoji"] for n, l in labels().items()}})
                case "GET", "/api/dashboard" | "/api/totals":
                    self.reply(dashboard(names=True))
                case "GET", "/api/analysis":
                    self.reply(analyze(q.get("p", "")))
                case "GET", "/api/listen":
                    self.reply_file(playable_file(q.get("p", "")))
                case "GET", "/api/transition":
                    self.reply(transition(q.get("a", ""), q.get("b", "")), "audio/mpeg")
                case "POST", "/api/announcement":
                    d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    self.reply(announce(d["text"], d["minutes"]))
                case "POST", "/api/schedule" | "/api/unschedule":
                    d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    set_slot(d) if u.path == "/api/schedule" else remove_slot(d["id"])
                    self.reply(schedule())
                case "POST", "/api/personal":
                    d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if d["action"] not in ("create", "save", "rename", "delete"):
                        raise StudioError("Unknown action.")
                    change_personal(d["action"], d["who"], d["name"], [track(p)["p"] for p in d.get("set", [])], " ".join(d.get("new", "").split()))
                    self.reply(personal_sets())
                case "POST", "/api/skip":
                    skip(json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))["track_id"])
                    self.reply({})
                case "POST", "/api/remove":
                    d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    remove([track(p)["p"] for p in d["paths"]], d["out"] is True)
                    self.reply({})
                case "POST", "/api/tags":
                    d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    self.reply(change_tags([track(p)["p"] for p in d["paths"]], d["add"], d["drop"]))
                case "POST", "/api/draft" | "/api/queue" | "/api/sets":
                    d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    paths = [track(p)["p"] for p in d["set"]]
                    if u.path == "/api/draft":
                        save("draft.json", {"set": paths, "base": [track(p)["p"] for p in d["base"]]})
                    elif u.path == "/api/queue":
                        send("file", prepare_queue(paths))
                    else:
                        f, sets = DATA / "reserve" / f"{d['name']}.txt", [s["name"] for s in reserve_sets()]
                        if d.get("is_new"):
                            if not paths or not re.fullmatch(SET_NAME, d["name"]):
                                raise StudioError("This set is empty, or its name will not do.")
                            if d["name"].split(" ", 1)[1].casefold() in [n.split(" ", 1)[-1].casefold() for n in sets]:
                                raise StudioError("The radio already has a set with this name. Reload the page to see it.")
                        elif d["name"] not in sets:
                            raise StudioError("This set no longer exists.")
                        f.write_text("\n".join(paths) + "\n")
                        try:
                            send("dj", prepare_reserve())
                        except BaseException:
                            if d.get("is_new"):
                                f.unlink()  # else "already has a set with this name" on the next try
                            raise
                    self.reply({})
                case _:
                    self.reply({"error": "Introuvable"}, code=404)
        except StudioError as e:
            self.reply({"error": str(e)}, code=400)
        except subprocess.TimeoutExpired:
            self.reply({"error": "The radio takes too long to answer. Try again in a while."}, code=504)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd")
    sp.add_parser("index").add_argument("playlist", metavar="list", nargs="?")
    sp.add_parser("search").add_argument("words", metavar="words", nargs="+")
    sp.add_parser("queue").add_argument("playlist", metavar="list")
    where = sp.choices["queue"].add_mutually_exclusive_group()
    for w in "prepend", "append":
        where.add_argument(f"--{w}", dest="where", action="store_const", const=w)
    sp.add_parser("sets")
    sp.add_parser("events").add_argument("id", metavar="code", nargs="?")
    sp.add_parser("event").add_argument("id", metavar="code")
    sp.choices["event"].add_argument("playlist", metavar="list")
    sp.add_parser("note").add_argument("id", metavar="code")
    sp.choices["note"].add_argument("text", metavar="text")
    for c in "event", "note":
        sp.choices[c].add_argument("--date")
    sp.add_parser("personal")
    sp.add_parser("hearts").add_argument("--raw", action="store_true")
    sp.add_parser("pull")
    # between studios, see forward()
    sp.add_parser("genres")
    sp.add_parser("receive-index")
    sp.add_parser("receive-genres")
    sp.add_parser("give").add_argument("kind", choices=["reserve", "personal"])
    sp.add_parser("put").add_argument("kind", choices=["reserve", "personal"])
    sp.choices["put"].add_argument("--seen", default="")
    for c in "queue", "sets", "personal", "put":
        sp.choices[c].add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    try:
        if REMOTE and a.cmd in ("index", "queue", "sets", "personal", "hearts", "pull", "events", "event", "note", "genres"):
            forward(a)
        elif a.cmd == "pull":
            raise StudioError("STUDIO_REMOTE is not set: the sets are already here.")
        elif a.cmd == "receive-index":
            fresh = json.loads(gzip.decompress(sys.stdin.buffer.read()))
            if not fresh or not all(x["p"].startswith("library/") and ".." not in Path(x["p"]).parts for x in fresh):
                raise StudioError("Index refused.")
            save("index.json", fresh)
            # tags may have changed for tracks already sent
            refresh_pages([x["p"] for x in fresh])
        elif a.cmd == "genres":
            check_genres(load("genres.json", {}))
        elif a.cmd == "receive-genres":
            save("genres.json", check_genres(json.loads(sys.stdin.buffer.read())))
            refresh_pages(index())
        elif a.cmd == "give":
            sys.stdout.buffer.write(pack(DATA / a.kind))
        elif a.cmd == "put":
            lines = put(a.kind, a.seen, a.dry_run)
            if a.dry_run:
                print("\n".join(lines))
            if a.kind == "reserve":
                print(f"{'Ready' if a.dry_run else 'Sent'}: {len(lines)} tracks", file=sys.stderr)
        elif a.cmd == "index":
            build_index(a.playlist)
        elif a.cmd == "search":
            for f in search(a.words):
                print(f["p"])
        elif a.cmd == "events":
            for e in [find_slot(a.id)] if a.id else schedule():
                when = datetime.fromtimestamp(e["next"]).strftime("%Y-%m-%d %H:%M")
                print(f"{e['id']}  {when}  {e['minutes']} min  {len(e['tracks'])} tracks  {'every week' if e['weekly'] else 'once'}  {e['name']}")
            if a.id:
                note = e.get("notes", {}).get(week_of(e["next"]), "") if e["weekly"] else ""
                print("Text:", e.get("text") or "none", *([f"\nThis time: {note}"] if note else []))
                if e.get("sets"):
                    print("To pick from:", " + ".join(e["sets"]))
                for w, l in sorted(e["lists"].items()) if e["weekly"] else [("", e["tracks"])]:
                    print(f"\nPlaylist of {datetime.fromtimestamp(slot_date(e, w) if w >= week_of(e['next']) else datetime.fromisoformat(w).timestamp()):%Y-%m-%d}{' (picked by the DJ)' if w in e.get('auto', []) else ''}:" if w else "", *l, sep="\n")
        elif a.cmd == "event":
            at = fill_slot(a.id, parse_list(sys.stdin.read() if a.playlist == "-" else Path(a.playlist).read_text()), a.date)
            print(f"It is on the programme of {datetime.fromtimestamp(at):%Y-%m-%d}.")
        elif a.cmd == "note":
            first = note_slot(a.id, sys.stdin.read() if a.text == "-" else a.text, a.date)
            kept = find_slot(a.id)
            print(f"{'Noted' if (kept['notes'].get(week_of(first)) if kept['weekly'] else kept['text']) else 'Text removed'} for {datetime.fromtimestamp(first):%Y-%m-%d}.")
        elif a.cmd == "personal":
            send_people(a.dry_run)
        elif a.cmd == "hearts":
            n = len(hearts())
            print((DATA / "hearts.jsonl").read_text() if a.raw else f"{n} hearts in data/hearts.jsonl\n", end="")
        elif a.cmd in ("queue", "sets"):
            if a.cmd == "queue" and a.where and not a.dry_run:
                paths = list(dict.fromkeys(track(p)["p"] for p in parse_list(sys.stdin.read() if a.playlist == "-" else Path(a.playlist).read_text())))
                if not paths:
                    raise StudioError("The list is empty.")
                return print(f"Added: {len(paths)} tracks. The queue now has {extend_queue(paths, a.where)}.", file=sys.stderr)
            if a.cmd == "queue":
                lines = prepare_queue(parse_list(sys.stdin.read() if a.playlist == "-" else Path(a.playlist).read_text()))
            else:
                lines = prepare_reserve()
            if a.dry_run:
                print("\n".join(lines))
            else:
                send("file" if a.cmd == "queue" else "dj", lines)
            print(f"{'Ready' if a.dry_run else 'Sent'}: {len(lines)} tracks", file=sys.stderr)
        elif REMOTE:
            print("The studio is remote: see STUDIO_REMOTE")
        else:
            index()
            print(f"Studio: http://{HOSTS[0]}", flush=True)
            if ALLOWED or os.environ.get("STUDIO_ONLINE"):  # from the laptop, this would overwrite the radio's schedule
                threading.Thread(target=keep_schedule, daemon=True).start()
            ThreadingHTTPServer((LISTEN, PORT), Handler).serve_forever()
    except StudioError as e:
        sys.exit(str(e))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
