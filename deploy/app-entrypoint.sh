#!/bin/sh
# 컨테이너 시작 시: DB 구조를 최신으로 맞추고, 기본 계정을 만든 뒤 웹 서버를 실행합니다.
set -e

echo "[jukebox] 데이터베이스 마이그레이션 적용"
python -m alembic upgrade head

echo "[jukebox] 기본 관리자·학생 계정 확인"
python -m scripts.seed_demo

echo "[jukebox] 웹 서버 시작 (포트 8000)"
exec python -m uvicorn backend.app.main:app \
    --host 0.0.0.0 --port 8000 \
    --proxy-headers --forwarded-allow-ips="*"
