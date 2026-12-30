# One image per service, see docker-compose.yml. The radio's name and address are written in at build time.
FROM nginx:alpine AS web
ARG RADIO_NAME RADIO_URL
COPY server/nginx.conf /etc/nginx/conf.d/default.conf
COPY server/public /srv/site
RUN sh -c 'esc() { printf "%s" "$1" | sed "s/[&|\\\\]/\\\\&/g"; }; sed -i "s|http://localhost:8080|$(esc "$RADIO_URL")|g; s|Radio DIY|$(esc "$RADIO_NAME")|g" /srv/site/index.html /srv/site/radio.m3u' \
 && ln -s all/public /srv/state && ln -s all/memory /srv/memory

FROM debian:trixie-slim AS icecast
RUN apt-get update && apt-get install -y --no-install-recommends icecast2 && rm -rf /var/lib/apt/lists/*
COPY server/icecast.xml /etc/icecast.template.xml
USER icecast2
CMD ["sh", "-c", "umask 077; sed \"s/@SOURCE@/$SOURCE_PASSWORD/; s/@ADMIN@/$ADMIN_PASSWORD/\" /etc/icecast.template.xml > /tmp/icecast.xml && exec icecast2 -c /tmp/icecast.xml"]

FROM savonet/liquidsoap:v2.4.x-latest AS liquidsoap
COPY server/radio.liq /radio.liq
CMD ["/radio.liq"]

FROM python:3.13-slim AS studio
ARG RADIO_NAME RADIO_URL
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg rclone ca-certificates && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir mutagen==1.47.0 pillow==12.0.0
WORKDIR /studio
COPY studio.py studio.html ./
COPY server server
RUN bash -c 'esc() { printf "%s" "$1" | sed "s/[&|\\\\]/\\\\&/g"; }; sed -i "s|http://localhost:8080|$(esc "$RADIO_URL")|g; s|Radio DIY|$(esc "$RADIO_NAME")|g" studio.html studio.py'
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 STUDIO_ONLINE=1 STUDIO_LISTEN=0.0.0.0 STUDIO_STATE=http://web/state.json \
 STUDIO_MUSIC=/music STUDIO_DATA=/data STUDIO_MEMORY=/state/memory STATE=/state MUSIC=/music
CMD ["python3", "studio.py"]
