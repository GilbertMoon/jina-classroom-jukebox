#!/bin/sh
# MPD 설정 파일을 환경변수로 만든 뒤 MPD를 포그라운드로 실행합니다.
#   MPD_AUDIO_OUTPUT=pulse  PulseAudio/PipeWire (Ubuntu 데스크톱, WSL)
#   MPD_AUDIO_OUTPUT=alsa   사운드카드 직접 출력 (Ubuntu 서버)
#   MPD_AUDIO_OUTPUT=null   소리 없이 동작만 확인
set -e

OUTPUT="${MPD_AUDIO_OUTPUT:-alsa}"
CONF=/etc/jukebox-mpd/mpd.conf

case "$OUTPUT" in
  pulse)
    AUDIO_BLOCK="audio_output {
    type        \"pulse\"
    name        \"Classroom speaker (PulseAudio)\"
    server      \"${PULSE_SERVER:-unix:/run/pulse/native}\"
    mixer_type  \"software\"
}"
    ;;
  alsa)
    AUDIO_BLOCK="audio_output {
    type        \"alsa\"
    name        \"Classroom speaker (ALSA)\"
    device      \"${ALSA_DEVICE:-default}\"
    mixer_type  \"software\"
}"
    ;;
  null)
    AUDIO_BLOCK="audio_output {
    type        \"null\"
    name        \"No sound (test)\"
    mixer_type  \"software\"
}"
    ;;
  *)
    echo "알 수 없는 MPD_AUDIO_OUTPUT 값입니다: $OUTPUT (pulse|alsa|null)" >&2
    exit 1
    ;;
esac

PASSWORD_LINE=""
if [ -n "$MPD_PASSWORD" ]; then
  PASSWORD_LINE="password \"${MPD_PASSWORD}@read,add,control,admin\""
fi

cat > "$CONF" <<EOF
music_directory     "/srv/jukebox/media"
playlist_directory  "/var/lib/mpd/playlists"
db_file             "/var/lib/mpd/tag_cache"
state_file          "/var/lib/mpd/state"
log_file            "/dev/stdout"
bind_to_address     "0.0.0.0"
port                "6600"
auto_update         "yes"
restore_paused      "yes"
replaygain          "track"
$PASSWORD_LINE
$AUDIO_BLOCK
EOF

echo "[mpd] 오디오 출력: $OUTPUT"
exec mpd --no-daemon --stderr "$CONF"
