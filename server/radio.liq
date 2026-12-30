settings.server.telnet.set(false)

# /music (read-only): file.m3u = tracks picked by the owner, played once; dj.m3u = the DJ's sets, looped;
# slots.m3u = the scheduled slots, before the DJ and after the owner's queue; skip = key of the track to cut short.
# /state (writable): rest of the queue, last DJ track, history, state read by the page, rewindable live.
def annotated_lines(f) =
  if file.exists(f) then
    list.filter(fun (l) -> string.contains(prefix="annotate:", l), file.lines(f))
  else [] end
end
def write_state(f, text) =
  file.write(data=text, atomic=true, temp_dir="/state", f)
end

pending = ref(annotated_lines("/state/file.m3u"))
dj = ref(annotated_lines("/music/dj.m3u"))
last = ref(if file.exists("/state/last") then file.contents("/state/last") else "" end)
history = ref(if file.exists("/state/played.jsonl") then file.lines("/state/played.jsonl") else [] end)

# The DJ list from the track after the last played one: it resumes at the right spot after an addition or a restart.
# A track is identified by its key: the rest of the line changes when it is analysed again.
def key_of(l) = list.assoc(default=l, 1, r/track_id="([0-9a-f]+)"/.exec(l)) end
# The same track may sit in several sets: its set tells which one was playing.
def set_of(l) = list.assoc(default="", 1, r/,set="((?:[^"\\]|\\.)*)"/.exec(l)) end
def after(~loop=true, previous, lines) =
  n = list.length(lines)
  i = ref(-1)
  # In another set only if its own was renamed. Not found: the studio already sent the list from the right place.
  key = key_of(previous)
  own = set_of(previous)
  list.iteri(fun (k, l) -> if key_of(l) == key and set_of(l) == own then i := k end, lines)
  if i() < 0 and key != "" and not list.exists(fun (l) -> set_of(l) == own, lines) then
    list.iteri(fun (k, l) -> if key_of(l) == key then i := k end, lines)
  end
  list.init(if loop or i() < 0 then n else n - 1 - i() end, fun (k) -> list.nth(default="", lines, (i() + 1 + k) mod n))
end
# Skips what was on air in the last 5 hours, whoever chose it.
def dj_order() =
  lines = after(last(), dj())
  recent = list.filter_map(fun (x) -> begin
    since = float_of_string(default=0., list.assoc(default="0", 1, r/"start":([0-9.]+)/.exec(x)))
    if since > time() - 18000. then list.assoc(default="", 1, r/"track_id":"([0-9a-f]*)"/.exec(x)) else null end
  end, history())
  # the whole list would take over a second, and the sound waits
  fresh = list.filter(fun (l) -> not list.mem(key_of(l), recent), list.prefix(60, lines))
  if fresh == [] then lines else fresh end
end

# Scheduled slots: each line carries the start and end of its slot. A slot shorter on music than on time loops,
# unless it is marked slot_once: it then ends with its last track, and slot_to is only a safety margin.
def number(l, r) = float_of_string(default=0., list.assoc(default="0", 1, r.exec(l))) end
def load_slots() =
  list.map(fun (l) -> {line = l, from = number(l, r/slot_from="([0-9]+)"/), until = number(l, r/slot_to="([0-9]+)"/)}, annotated_lines("/music/slots.m3u"))
end
slots = ref(load_slots())
last_slot = ref(if file.exists("/state/last_slot") then file.contents("/state/last_slot") else "" end)
def slot_order(t, previous) =
  now = list.filter(fun (s) -> s.from <= t and t < s.until, slots())
  lines = list.map(fun (s) -> s.line, now)
  same = list.exists(fun (s) -> s.from == number(previous, r/slot_from="([0-9]+)"/), now)
  after(loop=not list.exists(fun (l) -> r/slot_once="1"/.test(l), lines), if same then previous else "" end, lines)
end
def slot_at(t) = list.fold(fun (r, s) -> if s.from <= t and t < s.until then s.from else r end, 0., slots()) end

# state.json is public: no file paths, no playback settings.
def for_page(l) =
  l = string.replace(pattern="\":/music/library/.*$", fun (_) -> "\"", l)
  l = string.replace(pattern="liq_[a-z_]+=\"[^\"]*\",", fun (_) -> "", l)
  string.replace(pattern=",wave=\"[^\"]*\"", fun (_) -> "", l)
end
# What will play, track by track: each one is chosen at the time it should start.
ends_at = ref(0.)
def rec foresee(n, t, queue, slot, others) =
  if n == 0 then [] else
    scheduled = slot_order(t, slot)
    l = list.hd(default="", list.append(queue, list.append(scheduled, others)))
    if l == "" then [] else
      next = t + number(l, r/seconds="([0-9.]+)"/)
      if queue != [] then [l, ...foresee(n - 1, next, list.tl(queue), slot, others)]
      elsif scheduled != [] then [l, ...foresee(n - 1, next, [], l, others)]
      else [l, ...foresee(n - 1, next, [], slot, list.tl(others))] end
    end
  end
end
def publish_state() =
  sets = dj_order()
  upcoming = foresee(20, max(time(), ends_at()), pending(), last_slot(), list.append(sets, sets))
  data = {
    now = time(),
    queued = list.length(pending()),
    upcoming = list.map(for_page, upcoming),
    played = history()
  }
  write_state("/state/public/state.json", json.stringify(compact=true, data))
end

def log_entry(x) =
  history := list.append(list.prefix(79, [json.stringify(compact=true, x), ...history()]), [])
  write_state("/state/played.jsonl", string.concat(separator="\n", history()))
  publish_state()
end

# liquidsoap asks for the next track as soon as the current one starts. So it stays shown and saved as "upcoming"
# until the following request, which means it has started.
prepared = ref("")
def next_track() =
  l = prepared()
  if l != "" then
    if list.hd(default="", pending()) == l then
      pending := list.tl(pending())
      write_state("/state/file.m3u", string.concat(separator="\n", pending()))
    elsif number(l, r/slot_from="([0-9]+)"/) > 0. then
      last_slot := l
      write_state("/state/last_slot", l)
    else
      last := l
      write_state("/state/last", l)
    end
  end
  prepared := list.hd(default="", list.append(pending(), list.append(slot_order(time(), last_slot()), dj_order())))
  if prepared() == "" then null else request.create(prepared()) end
end

deck = request.dynamic(id="deck", synchronous=true, retry_delay=1., next_track)
music = deck
music = amplify(override="liq_amplify", 1., music)
# Cutting a track short: one second of fade, then the prepared track. The silence covers the switch.
cut_at = ref(0.)
music = amplify(override=null, {let t = time() - cut_at() if t < 0.8 then 1. - t / 0.8 elsif t < 1.1 then 0. else 1. end}, music)

current = ref([])
def note_track(resumed, m) =
  if not resumed then ends_at := time() + float_of_string(default=0., m["seconds"]) end
  log_entry({
    start = time(), artist = m["artist"], title = m["title"], track_id = m["track_id"],
    by = m["by"], set = m["set"], seconds = float_of_string(default=0., m["seconds"]),
    live = false, resumed = resumed,
    cover = m["cover"], background = m["background"], ink = m["ink"], wave = m["wave"]
  })
end
music.on_metadata(synchronous=false, fun (m) -> if m["track_id"] != "" then current := m; note_track(false, m) end)

live = input.harbor("live", port=8005, user="source", password=environment.get("HARBOR_PASSWORD"))
live.on_connect(synchronous=false, fun (_) -> log_entry({
  start = time(), artist = "", title = "Live", track_id = "", by = "", set = "", seconds = 0., live = true, resumed = false,
  cover = "", background = "", ink = "", wave = ""
}))
live.on_disconnect(synchronous=false, fun () -> if current() != [] then note_track(true, current()) end)

# The prepared track may no longer be the right one: forget it, the engine asks for another.
def reprepare() =
  prepared := ""
  # emptying the queue is enough: the engine asks again at once, an extra fetch() would count the track as played
  deck.set_queue([])
  publish_state()
end
file.watch("/music/file.m3u", fun () -> begin
  pending := annotated_lines("/music/file.m3u")
  write_state("/state/file.m3u", string.concat(separator="\n", pending()))
  reprepare()
end)
file.watch("/music/dj.m3u", fun () -> begin dj := annotated_lines("/music/dj.m3u"); reprepare() end)
file.watch("/music/slots.m3u", fun () -> begin slots := load_slots(); reprepare() end)
# The key makes a late or repeated click harmless: only the track it was meant for is cut.
file.watch("/music/skip", fun () -> begin
  m = current()
  if m != [] and string.trim(file.contents("/music/skip")) == m["track_id"] and not live.is_ready() and time() - cut_at() > 2. then
    cut_at := time()
    thread.run(delay=1., fun () -> deck.skip())
  end
end)
# A slot opens or closes: the track on air finishes, the next one is chosen again.
slot_now = ref(slot_at(time()))
thread.run(every=2., fun () -> begin
  s = slot_at(time())
  if s != slot_now() then
    slot_now := s
    if pending() == [] then reprepare() end
  end
end)
publish_state()

# blank(): silence if everything is empty, the stream stays online.
radio = fallback(track_sensitive=false, [live, music, blank()])

output.icecast(
  %mp3(bitrate=192),
  host="icecast", port=8000, mount="/live.mp3",
  password=environment.get("SOURCE_PASSWORD"),
  name="Radio DIY", public=false,
  radio
)

# 1260 segments of 10 s = 3 h 30 of rewind. The time in their name lets the page find where a track starts.
output.file.hls(
  playlist="live.m3u8", segment_duration=10., segments=1260, segments_overhead=6,
  segment_name=fun (x) -> "#{x.stream_name}_#{x.position}_#{int_of_float(time() * 1000.)}.#{x.extname}",
  persist_at="/state/hls.json",
  "/state/public/hls",
  [("aac", %ffmpeg(format="mpegts", %audio(codec="aac", channels=2, ar=44100, b="192k")))],
  radio
)
