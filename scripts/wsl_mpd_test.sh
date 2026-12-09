#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MEDIA_DIR="$PROJECT_DIR/media"
MPD_DIR="$HOME/.config/mpd"
MPD_CONF="$MPD_DIR/mpd.conf"
PULSE_SOCKET="/mnt/wslg/PulseServer"

echo "[1/5] WSLg 오디오 소켓 확인..."
if [[ ! -S "$PULSE_SOCKET" ]]; then
  echo "ERROR: $PULSE_SOCKET 소켓을 찾지 못했습니다. WSLg가 활성화되어 있는지 확인해 주세요."
  exit 1
fi
echo "  OK: $PULSE_SOCKET"

echo "[2/5] mpd / mpc 설치 확인..."
for cmd in mpd mpc; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: '$cmd' 명령이 없습니다. 먼저 아래 명령으로 설치해 주세요:"
    echo "  sudo apt update && sudo apt install -y mpd mpc pulseaudio-utils"
    exit 1
  fi
done

echo "[3/5] WSL 전용 MPD 설정 작성 ($MPD_CONF)..."
mkdir -p "$MPD_DIR/playlists" "$MEDIA_DIR"

cat > "$MPD_CONF" <<EOF
music_directory     "$MEDIA_DIR"
playlist_directory  "$MPD_DIR/playlists"
db_file             "$MPD_DIR/tag_cache"
log_file            "$MPD_DIR/mpd.log"
pid_file            "$MPD_DIR/pid"
state_file          "$MPD_DIR/state"

bind_to_address     "127.0.0.1"
port                "6600"
auto_update         "yes"
restore_paused      "yes"

audio_output {
    type            "pulse"
    name            "WSLg PulseAudio"
    server          "unix:$PULSE_SOCKET"
    mixer_type      "software"
}
EOF

echo "[4/5] 사용자 모드 MPD 재시작..."
if [[ -f "$MPD_DIR/pid" ]]; then
  mpd --kill "$MPD_CONF" 2>/dev/null || true
  sleep 0.5
fi

if ! mpd "$MPD_CONF"; then
  echo "ERROR: MPD 시작에 실패했습니다. 시스템 mpd 서비스가 6600 포트를 점유 중일 수 있습니다."
  echo "  해결: sudo systemctl disable --now mpd mpd.socket"
  echo "  로그 확인: cat $MPD_DIR/mpd.log"
  exit 1
fi

echo "[5/5] 테스트 음원 확인 및 재생..."
TARGET_FILE="$(find "$MEDIA_DIR" -maxdepth 2 -type f \( -iname '*.mp3' -o -iname '*.ogg' -o -iname '*.flac' -o -iname '*.wav' \) | head -n 1 || true)"

if [[ -z "$TARGET_FILE" ]]; then
  if command -v ffmpeg >/dev/null 2>&1; then
    TARGET_FILE="$MEDIA_DIR/wsl-test-tone.ogg"
    echo "  음원이 없어 3초 테스트 음원(OGG)을 생성합니다: $TARGET_FILE"
    ffmpeg -loglevel error -f lavfi -i "sine=frequency=523.25:duration=3" -y "$TARGET_FILE"
  else
    TARGET_FILE="$MEDIA_DIR/wsl-test-tone.wav"
    echo "  음원이 없어 3초 테스트 음원(WAV)을 생성합니다: $TARGET_FILE"
    python3 - "$TARGET_FILE" <<'PY'
import math, struct, sys, wave

out_path = sys.argv[1]
sample_rate = 44100
notes = [(523.25, 0.4), (659.25, 0.4), (783.99, 0.4), (1046.50, 0.8)]
with wave.open(out_path, "wb") as wf:
    wf.setnchannels(1)
    wf.setsampwidth(2)
    wf.setframerate(sample_rate)
    frames = bytearray()
    for freq, dur in notes:
        total = int(sample_rate * dur)
        for i in range(total):
            env = min(1.0, i / 400.0, (total - i) / 400.0)
            val = int(16000 * env * math.sin(2.0 * math.pi * freq * i / sample_rate))
            frames.extend(struct.pack("<h", val))
    wf.writeframes(frames)
PY
  fi
fi

REL_PATH="${TARGET_FILE#"$MEDIA_DIR/"}"
echo "  재생 대상: $REL_PATH"
mpc -h 127.0.0.1 -p 6600 update --wait >/dev/null
mpc -h 127.0.0.1 -p 6600 clear >/dev/null
mpc -h 127.0.0.1 -p 6600 add "$REL_PATH"
mpc -h 127.0.0.1 -p 6600 volume 35 >/dev/null
mpc -h 127.0.0.1 -p 6600 play
echo "--- mpc status ---"
mpc -h 127.0.0.1 -p 6600 status
