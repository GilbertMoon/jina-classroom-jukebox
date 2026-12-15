# 교실 스피커로 소리를 내보내는 MPD 오디오 서버 이미지
FROM debian:trixie-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends mpd alsa-utils pulseaudio-utils \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /var/lib/mpd/playlists /etc/jukebox-mpd \
    && chmod -R 1777 /var/lib/mpd /etc/jukebox-mpd

COPY entrypoint.sh /usr/local/bin/mpd-entrypoint
RUN chmod 0755 /usr/local/bin/mpd-entrypoint

ENV HOME=/tmp
EXPOSE 6600
ENTRYPOINT ["mpd-entrypoint"]
