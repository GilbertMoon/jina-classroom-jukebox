#!/usr/bin/env bash
# AX2 Classroom Jukebox 우분투 실행 도우미
#
#   ./scripts/jukebox.sh install-docker   Docker 설치 (처음 한 번, sudo 필요)
#   ./scripts/jukebox.sh start            설정 생성 + 빌드 + 실행 + 접속 안내
#   ./scripts/jukebox.sh stop             중지
#   ./scripts/jukebox.sh restart          재시작
#   ./scripts/jukebox.sh status           상태 확인
#   ./scripts/jukebox.sh logs [app|mpd|postgres]   로그 보기
#   ./scripts/jukebox.sh admin-password   관리자 비밀번호 변경
#   ./scripts/jukebox.sh info             접속 주소·계정 다시 보기
#   ./scripts/jukebox.sh update           최신 코드 받아서 다시 빌드
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

ENV_FILE="$ROOT/.env"
OVERRIDE_FILE="$ROOT/compose.override.yaml"
ADMIN_EMAIL="admin@jukebox.local"
STUDENT_EMAIL="student@jukebox.local"

info() { printf '\033[1;34m[jukebox]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[jukebox]\033[0m %s\n' "$*" >&2; }
fail() { printf '\033[1;31m[jukebox]\033[0m %s\n' "$*" >&2; exit 1; }

random_secret() { head -c "${1:-24}" /dev/urandom | od -An -tx1 | tr -d ' \n'; }

env_get() {
  [ -f "$ENV_FILE" ] || return 0
  grep -E "^$1=" "$ENV_FILE" | tail -n1 | cut -d= -f2- || true
}

env_set() {
  local key="$1" value="$2"
  if grep -qE "^${key}=" "$ENV_FILE"; then
    sed -i "s|^${key}=.*|${key}=${value}|" "$ENV_FILE"
  else
    printf '%s=%s\n' "$key" "$value" >> "$ENV_FILE"
  fi
}

compose() {
  HOST_UID="$(id -u)" HOST_GID="$(id -g)" docker compose "$@"
}

require_docker() {
  command -v docker >/dev/null 2>&1 \
    || fail "Docker가 없습니다. 먼저 './scripts/jukebox.sh install-docker'를 실행해 주세요."
  docker compose version >/dev/null 2>&1 \
    || fail "Docker Compose v2가 없습니다. './scripts/jukebox.sh install-docker'를 실행해 주세요."
  docker info >/dev/null 2>&1 \
    || fail "Docker에 접근할 수 없습니다. 'sudo usermod -aG docker $USER' 후 다시 로그인했는지 확인해 주세요."
}

install_docker() {
  info "Docker와 Docker Compose를 설치합니다 (sudo 비밀번호가 필요할 수 있습니다)."
  sudo apt-get update
  sudo apt-get install -y docker.io docker-compose-v2
  sudo systemctl enable --now docker
  sudo usermod -aG docker "$USER"
  info "설치 완료. 로그아웃 후 다시 로그인한 뒤 './scripts/jukebox.sh start'를 실행해 주세요."
}

# 처음 실행이면 .env를 만들고 비밀값을 무작위로 채웁니다.
GENERATED_ADMIN_PASSWORD=""
ensure_env() {
  if [ ! -f "$ENV_FILE" ]; then
    info ".env가 없어 새로 만듭니다."
    cp "$ROOT/.env.example" "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    GENERATED_ADMIN_PASSWORD="$(random_secret 6)"
    env_set APP_ENV production
    env_set SESSION_HTTPS_ONLY false
    env_set SESSION_SECRET "$(random_secret 32)"
    env_set POSTGRES_PASSWORD "$(random_secret 16)"
    env_set DEMO_ADMIN_PASSWORD "$GENERATED_ADMIN_PASSWORD"
    env_set DEMO_STUDENT_PASSWORD "$(random_secret 6)"
    env_set PLAYER_BACKEND mpd
    env_set YTDLP_ENABLED true
    env_set LOUDNORM_ON_UPLOAD true
  fi
  [ -n "$(env_get POSTGRES_PASSWORD)" ] || {
    warn ".env에 POSTGRES_PASSWORD가 없어 새로 만듭니다."
    env_set POSTGRES_PASSWORD "$(random_secret 16)"
  }
  [ -n "$(env_get SESSION_SECRET)" ] && [ "$(env_get SESSION_SECRET)" != "replace-with-a-long-random-secret" ] \
    || env_set SESSION_SECRET "$(random_secret 32)"
  mkdir -p "$ROOT/media"
}

# 이 컴퓨터에서 스피커로 소리를 보낼 방법을 찾아 compose.override.yaml을 만듭니다.
configure_audio() {
  local mode uid pulse_dir cookie
  mode="$(env_get MPD_AUDIO_OUTPUT)"
  uid="$(id -u)"
  pulse_dir="${XDG_RUNTIME_DIR:-/run/user/$uid}/pulse"
  cookie="$HOME/.config/pulse/cookie"

  if [ -z "$mode" ] || [ "$mode" = "auto" ]; then
    if [ -S /mnt/wslg/PulseServer ]; then mode="pulse-wsl"
    elif [ -S "$pulse_dir/native" ]; then mode="pulse"
    elif [ -d /dev/snd ]; then mode="alsa"
    else mode="null"
    fi
  fi

  {
    echo "# ./scripts/jukebox.sh 가 자동으로 만든 파일입니다. (스피커 연결: $mode)"
    echo "services:"
    echo "  mpd:"
    case "$mode" in
      pulse-wsl)
        echo "    environment:"
        echo "      MPD_AUDIO_OUTPUT: pulse"
        echo "      PULSE_SERVER: unix:/mnt/wslg/PulseServer"
        echo "    volumes:"
        echo "      - /mnt/wslg:/mnt/wslg"
        ;;
      pulse)
        echo "    environment:"
        echo "      MPD_AUDIO_OUTPUT: pulse"
        echo "      PULSE_SERVER: unix:/run/pulse/native"
        [ -f "$cookie" ] && echo "      PULSE_COOKIE: /run/pulse-cookie"
        echo "    volumes:"
        echo "      - $pulse_dir:/run/pulse"
        [ -f "$cookie" ] && echo "      - $cookie:/run/pulse-cookie:ro"
        ;;
      alsa)
        echo "    environment:"
        echo "      MPD_AUDIO_OUTPUT: alsa"
        echo "    devices:"
        echo "      - /dev/snd:/dev/snd"
        echo "    group_add:"
        echo "      - \"$(getent group audio | cut -d: -f3 || echo 29)\""
        ;;
      null)
        warn "스피커 장치를 찾지 못했습니다. 소리 없이 실행합니다 (MPD_AUDIO_OUTPUT=null)."
        echo "    environment:"
        echo "      MPD_AUDIO_OUTPUT: \"null\""
        ;;
      *)
        fail "MPD_AUDIO_OUTPUT 값은 auto, pulse, alsa, null 중 하나여야 합니다: $mode"
        ;;
    esac
  } > "$OVERRIDE_FILE"
  info "스피커 연결 방식: $mode"
}

wait_ready() {
  local port i
  port="$(env_get APP_PORT)"; port="${port:-8000}"
  info "서버가 준비되기를 기다립니다…"
  for i in $(seq 1 90); do
    if curl -fsS "http://127.0.0.1:${port}/health/ready" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  compose logs --tail 40 app >&2 || true
  fail "서버가 시작되지 않았습니다. './scripts/jukebox.sh logs app'으로 확인해 주세요."
}

print_info() {
  local port ips ip
  port="$(env_get APP_PORT)"; port="${port:-8000}"
  ips="$(hostname -I 2>/dev/null || true)"
  echo
  echo "================ AX2 Classroom Jukebox ================"
  echo " 관리자 페이지 : http://localhost:${port}/admin"
  for ip in $ips; do
    case "$ip" in *:*|172.1[7-9].*|172.2*|172.3[01].*) continue ;; esac
    echo " 교실 기기 접속: http://${ip}:${port}/login"
  done
  echo
  echo " 관리자 아이디 : ${ADMIN_EMAIL}"
  if [ -n "$GENERATED_ADMIN_PASSWORD" ]; then
    echo " 관리자 비밀번호: ${GENERATED_ADMIN_PASSWORD}   (지금 한 번만 표시됩니다)"
  else
    echo " 관리자 비밀번호: .env 파일의 DEMO_ADMIN_PASSWORD 값 (처음 계정이 만들어질 때의 값)"
  fi
  echo " 테스트 학생    : ${STUDENT_EMAIL} (비밀번호: .env의 DEMO_STUDENT_PASSWORD)"
  echo " 비밀번호 변경 : ./scripts/jukebox.sh admin-password"
  echo "======================================================="
}

cmd="${1:-help}"
case "$cmd" in
  install-docker)
    install_docker
    ;;
  start|up)
    require_docker
    ensure_env
    configure_audio
    info "컨테이너를 빌드하고 시작합니다 (처음에는 몇 분 걸릴 수 있습니다)."
    compose up -d --build
    wait_ready
    print_info
    ;;
  stop|down)
    require_docker
    compose down
    ;;
  restart)
    require_docker
    configure_audio
    compose up -d --build
    wait_ready
    print_info
    ;;
  status|ps)
    require_docker
    compose ps
    ;;
  logs)
    require_docker
    shift || true
    compose logs -f --tail 100 "$@"
    ;;
  admin-password)
    require_docker
    email="${2:-$ADMIN_EMAIL}"
    compose exec app python -m scripts.set_password "$email"
    ;;
  info)
    print_info
    ;;
  update)
    require_docker
    git -C "$ROOT" pull --ff-only
    configure_audio
    compose up -d --build
    wait_ready
    print_info
    ;;
  help|-h|--help|*)
    sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
    ;;
esac
