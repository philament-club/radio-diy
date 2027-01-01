# Radio DIY

A small web radio of your own: your music, on air day and night, on a page your friends open and listen to together.

![The public page: the track on air in giant letters, its cover, its waveform and the playlist](docs/page.webp)

The pictures show the radio this was made for, in French. Yours speaks English.

- **One radio, the same for everyone.** Rewind up to 3 h 30, replay past tracks, then come back to live.
- **A studio** to prepare what plays: your queue, sets that loop, a weekly programme, a banner, going live with Mixxx.
- **Volumes levelled and silences trimmed** without re-encoding. An album played in order keeps its own pauses.
- **Sharing**: a link to a track, from a given second; hearts and requests; a personal playlist per friend, behind a secret link.
- **No tracking, no ads, no framework**: two HTML pages, one Python file, liquidsoap, Icecast and nginx.

## Start

You need Docker with Compose, and some music.

```sh
git clone https://github.com/philament-club/radio-diy && cd radio-diy
./start.sh
```

The first run writes `.env` with random passwords. Then:

1. Put your music in `music/`, best as `Artist/Album (Year)/NN Title.mp3` (or set `MUSIC_DIR` in `.env` and run `./start.sh` again). It is mounted read-only: nothing here changes your files. They must be readable by everyone (`chmod -R a+rX music`).
2. Read it: `docker compose exec studio python3 studio.py index`
3. Open the studio, http://localhost:8138, pick a few tracks and press “Send to the radio”.
4. Listen: http://localhost:8080

mp3, flac, m4a, ogg, opus and wma are read. Covers come from the files, else from the Cover Art Archive.

## What plays

In this order: someone live, the slots of the programme, your queue (played once, it waits for the end of a slot), the 🤖 DJ's sets (in a loop), silence.

The “🤖 DJ” is a list of sets, nothing more: one text file per set in `data/reserve/`, `NN Name.txt`, one `library/Artist/Album/NN Title.mp3` path per line. Create them in the studio, or by hand followed by:

```sh
docker compose exec studio python3 studio.py sets
```

A person can be that DJ, or a script, or an AI agent with the command line. The top of `studio.py` lists the commands.

![The studio: the queue as a strip of coloured tracks, and the library below](docs/studio.webp)

![The studio's week: slots to come in colour, those already played in grey](docs/week.webp)

![The programme on the public page, as a calendar](docs/programme.webp)

<img src="docs/phone.webp" width="300" alt="The public page on a phone">

To go live, point Mixxx (Icecast 2, mount `live`, port 8005, user `source`, `LIVE_PASSWORD` from `.env`) at the machine. The radio switches to you, and back when you stop.

## Put it online

**The studio has no login. Never expose port 8138.** Reach it through a VPN or an SSH tunnel (`ssh -L 8138:127.0.0.1:8138 your-server`).

For the page: set `RADIO_NAME` and `RADIO_URL` in `.env`, run `./start.sh`, and put your HTTPS reverse proxy in front of port 8080. In `server/nginx.conf`, uncomment `set_real_ip_from` with the proxy's address, or all your listeners will share one rate limit. The page asks search engines not to index it.

Port 8005 takes the live sound, protected by its password only, in clear: keep it on a VPN too.

**Only broadcast music you have the right to broadcast.** The rules, and the fees owed to authors and performers, depend on your country, even for a small radio.

## Good to know

- `STUDIO_ALLOWED` (addresses, behind a proxy that sets `X-Forwarded-For`) and `STUDIO_HOST` restrict who may open the studio. See the settings at the top of `studio.py`.
- The dashboard counts VLC listeners. Listeners on the page, listening time and cities need a small collector of your own that reads the web server's log: `/heard.json` is requested once a minute while the sound plays. Without it, those boxes stay empty.
- Genres and moods for the search go in `data/genres.json`: `{"artists": {"Nina Simone": ["jazz"]}, "albums": {}, "tracks": {}, "synonyms": {"party": "funk"}}`.
- “Top up” adds tracks from sets that go well together; “Shuffle” only changes the order. To say which go well together, fill in `CHORDS` in `studio.html`.
- Back up `data/`. The rest can be rebuilt.
- Tests: `./test_studio.sh` (needs ffmpeg, rclone, node and [uv](https://docs.astral.sh/uv/)).

This repository is generated from a radio that runs every day: an English copy is published at each change. Issues are welcome; a pull request will be carried over by hand.

## Licence

[WTFPL](LICENSE), without any warranty. Bundled: [hls.js](licenses/hls.js.txt) (Apache 2.0), [Anton](licenses/anton.txt) (OFL 1.1) and [Pictos](https://github.com/philament-club/pictos), the drawings that replace the emoji ([OFL 1.1](licenses/pictos.txt)). These three keep their own licences; the covers in the pictures belong to their owners.
