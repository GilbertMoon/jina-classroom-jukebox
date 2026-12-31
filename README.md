# AX2 Classroom Jukebox

강의실에서 정해진 시간에 음악을 자동으로 재생하고, 학생의 신청곡과 관리자의 선곡·재생 제어를 지원하기 위한 학습 프로젝트입니다.

현재 단계는 **STEP 10: Ubuntu MPD 실제 재생 연결**입니다. 개발 환경에서는 모의 플레이어를 유지하고 강의실 서버에서 MPD를 선택할 수 있습니다.

## 우분투에서 바로 실행하기 (Docker)

웹 서버·PostgreSQL·MPD(스피커 출력)를 컨테이너로 한 번에 실행합니다.
Ubuntu 22.04 이상(데스크톱·서버·WSL)에서 저장소 최상위 폴더 기준으로 실행합니다.

```bash
# 1) 처음 한 번: Docker 설치 (설치 후 로그아웃 → 다시 로그인)
./scripts/jukebox.sh install-docker

# 2) 실행: .env 자동 생성, 스피커 연결 방식 자동 감지, 빌드·실행, 접속 안내 출력
./scripts/jukebox.sh start
```

실행이 끝나면 접속 주소와 관리자 계정이 화면에 표시됩니다.

| 명령 | 하는 일 |
|---|---|
| `./scripts/jukebox.sh start` | 설정 생성 + 빌드 + 실행 + 접속 안내 |
| `./scripts/jukebox.sh stop` | 중지 (데이터는 유지) |
| `./scripts/jukebox.sh status` | 컨테이너 상태 |
| `./scripts/jukebox.sh logs app` | 웹 서버 로그 (`mpd`, `postgres`도 가능) |
| `./scripts/jukebox.sh admin-password` | 관리자 비밀번호 변경 |
| `./scripts/jukebox.sh info` | 접속 주소·계정 안내 다시 보기 |
| `./scripts/jukebox.sh update` | 최신 코드 받아서 다시 빌드 |

스피커 연결은 자동으로 고릅니다: WSL(WSLg) → PulseAudio/PipeWire(우분투 데스크톱) →
ALSA 사운드카드(우분투 서버) 순서이고, 장치가 없으면 소리 없이 실행합니다.
직접 정하려면 `.env`에 `MPD_AUDIO_OUTPUT=pulse`, `alsa`, `null` 중 하나를 적습니다.
음원 파일은 저장소의 `media/` 폴더에, DB는 Docker 볼륨에 보관됩니다.

### 학생 비밀번호 초기화

1. 관리자는 **학생 관리 → 비밀번호 초기화**에서 학생 이름 또는 이메일로 검색하고 본인을 확인합니다.
2. 대상 계정을 확인한 뒤 **초기화 및 코드 발급**을 누릅니다. 해당 학생의 기존 비밀번호와 로그인 세션이 즉시 무효화됩니다.
3. 학생에게 코드를 개인적으로 전달합니다. 코드는 창을 닫으면 다시 볼 수 없으며 발급 후 15분 이내에 한 번만 사용할 수 있습니다. 재발급하면 이전 코드는 무효화됩니다.
4. 학생은 로그인 화면의 **비밀번호를 잊으셨나요?**에서 가입 이메일과 코드, 새 비밀번호를 입력하고 변경한 비밀번호로 로그인합니다.

관리자 계정과 승인 대기·반려·비활성 계정은 이 기능의 대상에서 제외됩니다. 배포 시 웹 서비스 시작 전에 `alembic upgrade head`로 사용자 테이블을 갱신하세요.

### Slack 신청곡 알림과 승인

1. Slack 앱에 봇 권한 `chat:write`를 부여하고 설치한 뒤 알림을 받을 비공개 채널에 앱을 추가합니다.
2. 운영 서버의 `.env`에 `SLACK_BOT_TOKEN`, `SLACK_CHANNEL_ID`, `SLACK_TEAM_ID`, `SLACK_SIGNING_SECRET`을 넣습니다. 승인 담당자의 Slack 사용자 ID와 주크박스 관리자 UUID를 각각 `SLACK_APPROVER_USER_ID`, `SLACK_APPROVER_ADMIN_ID`에 넣습니다.
3. 저장소 루트에서 `docker compose up -d --build --no-deps app`을 실행해 웹 앱을 갱신합니다. 외부 HTTPS 주소가 웹 앱으로 연결되어 있다면 Slack 앱의 **Socket Mode**를 끄고 **Interactivity & Shortcuts**에서 Interactivity를 켠 뒤 Request URL을 `https://<주크박스 도메인>/api/slack/actions`로 지정합니다.
4. 테스트 신청을 추가해 채널에 알림이 도착하는지 확인한 뒤 Slack에서 승인하고 웹 승인함에서 상태를 확인합니다.

새 신청 알림에는 곡 제목, 신청한 사람의 이름, 승인 버튼이 표시됩니다. 자동 다운로드가 켜져 있고 음원이 필요한 곡에는 **승인 및 다운로드**가 표시됩니다. 승인 후 같은 메시지에서 음원 준비 상태를 확인할 수 있습니다. 음원을 받지 못해 `음원 등록 대기`에 남은 곡은 같은 메시지의 **음원 다시 받기**로 다시 받을 수 있습니다. 같은 곡의 **함께 신청**은 별도 알림을 보내지 않습니다. Slack 발송 실패는 서버 로그에 남으며 신청은 웹에서 계속 확인할 수 있습니다.

### 관리자 페이지 접속

- 이 컴퓨터에서: <http://localhost:8000/admin>
- 교실의 다른 기기(학생 휴대폰 등)에서: `http://<이 컴퓨터 IP>:8000/login`
  (IP는 `start`/`info` 출력에 표시됩니다. 방화벽을 쓰면 `sudo ufw allow 8000/tcp`)
- 관리자 아이디: `admin@jukebox.local`
- 관리자 비밀번호: 처음 `start` 때 무작위로 만들어 한 번 보여 주며, `.env`의 `DEMO_ADMIN_PASSWORD`에 저장됩니다.
  계정은 **처음 만들어질 때의 값**으로 고정되므로, 나중에 `.env`를 고쳐도 바뀌지 않습니다.
  바꾸려면 `./scripts/jukebox.sh admin-password`를 사용합니다.
- 학생은 `/register`에서 가입하면 관리자 페이지 **가입 승인** 탭에 신청이 표시됩니다. 승인된 계정은 로그인할 수 있고, 반려된 계정은 사유를 확인할 수 있습니다.
  테스트용 학생 계정 `student@jukebox.local`의 비밀번호는 `.env`의 `DEMO_STUDENT_PASSWORD`입니다.

## 지금 구현된 기능

- FastAPI 웹 서버
- 서버 안내 응답: `GET /`
- 서버 생존 상태 확인: `GET /health/live`
- Swagger API 문서: `GET /docs`
- 관리자 모의 플레이어 화면: `GET /admin`
- 플레이어 상태와 재생 제어 API
- 볼륨·음소거 제어
- SQLAlchemy 데이터 모델 9개
- Alembic 데이터베이스 마이그레이션
- PostgreSQL 연결 준비 상태 확인
- 반복 실행 가능한 개발용 예시 데이터
- 서명된 쿠키 세션을 사용하는 로그인·로그아웃
- 학생(`student`)과 관리자(`admin`) 역할 구분
- 관리자 제어 요청의 CSRF 방어와 감사 로그
- 신청곡 화면: `GET /student` (학생과 관리자 모두 신청 가능)
- YouTube 주소 검증·정규화와 중복 신청 차단
- 본인의 신청곡과 처리 상태만 조회
- 관리자의 전체 신청곡 조회와 승인·반려
- 반려 사유, 검토 관리자와 검토 시각 기록
- 신청곡을 승인하면 yt-dlp로 음원까지 바로 받고, 받지 못한 곡만 이유와 함께 `음원 등록 대기`에 남기기 (`YTDLP_ENABLED=true`일 때)
- 승인된 곡의 MP3·OGG·FLAC 수동 업로드
- 파일 크기·내부 오디오 구조·재생 시간·SHA-256 중복 검사
- 이용 권한 확인 근거와 파일 메타데이터 저장
- 사용자 파일명 대신 곡 UUID로 안전하게 로컬 저장
- `READY` 곡 목록과 플레이리스트 조회
- 관리자 플레이리스트 생성·순서 저장·활성화
- 준비되지 않은 곡과 한 목록의 중복 곡 편성 차단
- 한 번에 하나의 플레이리스트만 활성화하고 변경 감사 로그 저장
- 음원이 준비된 신청곡을 고른 플레이리스트 맨 뒤에 자동으로 담기
- 새 신청곡을 신청한 순서대로 먼저 재생하고, 다 나오면 나머지 곡을 랜덤 재생
- 학생 화면의 `재생 목록` 탭에서 지금 나오는 노래와 다음에 나올 노래 보기 (순서 변경·삭제는 관리자만)
- 학생 5명이 스킵 투표를 누르면 다음 곡으로 넘기기
- 지금 나오는 곡에 바로 좋아요·아쉬워요를 누르고, 다른 사람이 누른 좋아요 수도 몇 초 안에 표시
- 관리자가 `지금 재생`에서 곡을 삭제하면 모든 플레이리스트에서도 빼고, 음원 라이브러리에서 되살리기 (신청한 학생에게는 반려가 아니라 `빠진 노래`로 표시)
- 관리자가 `지금 재생`에서 아직 안 나온 곡을 이번 대기열에서만 빼기 (플레이리스트에는 남김)
- 학생이 `내 신청`에서 승인된 자기 신청곡 빼기 (다른 학생도 신청한 곡은 남김)
- 학생이 `내 신청`에서 빠진 노래를 `재신청하기`로 바로 다시 신청하기 (승인은 다시 받음)
- 학생이 `내 신청`에서 빠졌거나 반려된 신청을 하나씩 또는 한 번에 지우기 (관리자에게는 그대로 표시)
- 아쉬워요가 8개 모인 곡은 관리자가 삭제한 것처럼 자동으로 빼기 (아쉬워요 개수는 관리자에게만 표시)
- 매일 자정에 `지금 재생`과 기본 플레이리스트에서 좋아요 많은 10곡만 남기고 나머지는 빼기. 아직 안 나온 신청곡과 따로 만든 플레이리스트의 곡은 그대로 두고, 관리자는 **신청곡 승인 → 빠진 노래 → 다시 넣기**로 신청과 음원을 복구할 수 있습니다. 자동 담기를 설정했다면 해당 플레이리스트에도 추가됩니다. 신청 기록이 없는 곡은 **음원 라이브러리 → 빠진 노래만 보기**에서 다시 넣을 수 있습니다.
- 요일·시작·종료 시간·볼륨별 자동 재생 스케줄
- 스케줄 겹침과 교차 자정 시간대 차단
- 서버 재시작 후 현재 시간대 자동 합류와 종료 시 자동 정지
- 재생 시작·종료 이력과 스케줄 변경 감사 로그
- 환경변수로 FakePlayer와 MPD 재생기 전환
- MPD 곡 목록 적재·재생·일시정지·정지·다음 곡·볼륨·음소거
- MPD 연결 상태 표시와 연결 실패 `503` 처리
- 재생 중에 시간이 3초 이상 멈추면 스피커 연결을 자동으로 다시 열기(곡마다 최대 3번, 스케줄러가 켜져 있을 때)
- MPD 음악 폴더 밖의 파일 경로 차단과 스케줄 실패 기록
- pytest 자동 테스트
- GitHub Actions 자동 테스트

## 폴더 구조

```text
jina-classroom-jukebox/
├── .github/workflows/test.yml  # GitHub에서 자동으로 테스트하는 설정
├── backend/
│   ├── app/main.py             # FastAPI 서버가 시작되는 파일
│   ├── app/api/auth.py         # 로그인·로그아웃 API
│   ├── app/security.py         # 비밀번호 해시와 CSRF 토큰
│   ├── app/api/player.py       # 플레이어 제어 API
│   ├── app/api/song_requests.py # 신청곡 등록·조회 API
│   ├── app/api/media.py        # 권한 확인 음원 업로드 API
│   ├── app/api/tracks.py       # 재생 준비가 끝난 곡 조회 API
│   ├── app/api/playlists.py    # 플레이리스트 생성·편성·활성화 API
│   ├── app/api/schedules.py    # 자동 재생 스케줄 관리 API
│   ├── app/youtube.py          # YouTube 주소 검증·정규화
│   ├── app/services/media.py   # 오디오 파일 구조·재생 시간 검사
│   ├── app/services/player.py  # 메모리에서 동작하는 FakePlayer
│   ├── app/services/scheduler.py # 현재 시간 검사와 자동 재생 실행
│   ├── app/services/mpd_player.py # Ubuntu MPD 연결 어댑터
│   ├── app/templates/          # 관리자 HTML 화면
│   ├── app/static/             # 화면 CSS와 JavaScript
│   └── tests/test_main.py      # 서버와 플레이어를 확인하는 자동 테스트
├── migrations/                 # 데이터베이스 구조 변경 이력
├── deploy/mpd.conf.example     # localhost 전용 MPD 설정 예시
├── docs/step-01-verification.md # STEP 01 완료 기준 검증 기록
├── docs/step-03-database.md     # PostgreSQL·Alembic 초보자 안내
├── docs/step-04-auth-verification.md # 로그인·권한 검증 안내
├── docs/ubuntu-mpd-setup.md    # Ubuntu 장비 연결 순서
├── scripts/seed_demo.py        # 개발용 예시 데이터 생성
├── alembic.ini                 # Alembic 설정
├── .env.example                # 환경변수 작성 예시(비밀값 없음)
├── .gitignore                  # GitHub에 올리지 않을 파일 목록
├── pytest.ini                  # pytest 설정
├── requirements.txt            # 서버 실행에 필요한 패키지
└── requirements-dev.txt        # 개발과 테스트에 필요한 패키지
```

## 처음 실행하기

아래 명령은 저장소의 최상위 폴더에서 실행합니다.

### 1. 가상환경 만들기

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Ubuntu/macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

가상환경은 이 프로젝트만을 위한 독립된 Python 작업 공간입니다. 다른 프로젝트의 패키지와 섞이는 것을 막아줍니다.

### 2. 패키지 설치하기

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
```

### 3. 자동 테스트 실행하기

```bash
pytest
```

`201 passed`가 표시되면 서버, API 문서, 로그인, 신청·음원·플레이리스트·스케줄과 Fake/MPD 재생 API가 정상이라는 뜻입니다.

### 4. 개발 서버 실행하기

```bash
python -m uvicorn backend.app.main:app --reload
```

브라우저에서 다음 주소를 확인합니다.

- 홈: <http://127.0.0.1:8000/>
- 상태 확인: <http://127.0.0.1:8000/health/live>
- DB 준비 상태: <http://127.0.0.1:8000/health/ready>
- API 문서: <http://127.0.0.1:8000/docs>
- 로그인: <http://127.0.0.1:8000/login>
- 학생 신청곡: <http://127.0.0.1:8000/student>
- 관리자 모의 플레이어: <http://127.0.0.1:8000/admin>

서버를 종료하려면 터미널에서 `Ctrl+C`를 누릅니다.

## 환경변수

`.env.example`을 복사하여 `.env`를 만듭니다. `.env`는 비밀정보가 들어갈 수 있으므로 Git에 저장하지 않습니다.

```powershell
Copy-Item .env.example .env
```

다음 값은 반드시 본인만 아는 값으로 바꿉니다.

- `SESSION_SECRET`: 로그인 쿠키의 위조 여부를 확인하는 긴 무작위 문자열
- `DEMO_ADMIN_PASSWORD`: 개발용 관리자 비밀번호
- `DEMO_STUDENT_PASSWORD`: 개발용 학생 비밀번호
- `MEDIA_ROOT`: 권한이 확인된 음원 파일을 저장할 비공개 폴더
- `MAX_MEDIA_SIZE_MB`: 음원 파일 하나의 최대 크기(MB, 기본 50)
- `SCHEDULER_ENABLED`: 자동 스케줄 실행 여부(`true` 또는 `false`)
- `SCHEDULER_INTERVAL_SECONDS`: 현재 시간 확인 간격(기본 1초, 최소 1초). 기존 환경에 값이 설정되어 있다면 5초 페이드아웃을 여러 단계로 적용할 수 있도록 1초로 조정하세요.
- `PLAYER_BACKEND`: 개발용 `fake` 또는 실제 장비용 `mpd`
- `MPD_HOST`, `MPD_PORT`: MPD 연결 주소와 포트
- `MPD_PASSWORD`: MPD에 비밀번호를 설정한 경우에만 입력
- `MPD_TIMEOUT_SECONDS`: 연결·음악 DB 갱신 제한 시간
- `MPD_MUSIC_ROOT`: MPD의 `music_directory`와 같은 절대 경로

예약 재생은 마지막 5초 동안 점검할 때마다 볼륨을 낮추고, 종료 시각 이후 첫 점검에서 정지합니다. 예약 중 수동 정지·일시정지는 동일한 편성이 유지되는 동안 존중하며, 종료 구간에서는 자동 보정이 볼륨을 올리지 않습니다. 다음 일정이나 편성 변경 시에는 해당 일정의 볼륨으로 재생을 시작합니다. 서버 재시작 시에는 현재 유효한 일정에 다시 합류합니다.
스케줄러는 한 프로세스에서만 활성화하세요. 여러 웹 워커를 실행할 때는 웹 워커의 자동 스케줄러를 끄고 한 인스턴스만 스케줄을 담당하도록 구성하세요.

음원을 업로드하는 서버에는 실행 경로에 FFmpeg가 필요합니다. Ubuntu에서는
`sudo apt install ffmpeg`로 설치할 수 있습니다. 새 업로드는 FFmpeg로 곡별
ReplayGain 보정값(dB)과 피크를 측정해 파일 태그로 저장합니다. MPD는 곡별
ReplayGain을 적용합니다. 기존 파일은 자동으로 다시 분석하지 않습니다.
새 음원은 UUID 기반 파일명으로 저장하고, MPD는 음악 루트를 기준으로 해당
파일을 읽습니다. 기존 절대 경로도 음악 루트 안에 있으면 계속 재생할 수 있습니다.

## PostgreSQL 데이터베이스 준비

처음 접하는 경우 [`STEP 03 PostgreSQL·Alembic 안내`](docs/step-03-database.md)를
먼저 읽으면 데이터베이스, 모델과 마이그레이션의 역할을 순서대로 이해할 수 있습니다.

먼저 PostgreSQL에 `jukebox` 데이터베이스와 전용 사용자를 준비합니다. 실제 비밀번호는 `.env`의 `DATABASE_URL`에만 작성하고 GitHub에는 올리지 않습니다.

PowerShell에서 현재 터미널에 연결 주소를 설정하는 예시입니다.

```powershell
$env:DATABASE_URL="postgresql+psycopg://jukebox:실제비밀번호@localhost:5432/jukebox"
```

Ubuntu/macOS 예시입니다.

```bash
export DATABASE_URL="postgresql+psycopg://jukebox:실제비밀번호@localhost:5432/jukebox"
```

데이터베이스 테이블을 최신 구조로 만듭니다.

```bash
python -m alembic upgrade head
```

현재 마이그레이션 버전을 확인하려면 다음 명령을 사용합니다.

```bash
python -m alembic current
```

개발용 계정과 테스트 곡 메타데이터를 한 번 넣으려면 다음 명령을 사용합니다. 여러 번 실행해도 같은 데이터가 중복 생성되지 않습니다.

```bash
python -m scripts.seed_demo
```

개발용 로그인 이메일은 아래와 같습니다. 비밀번호는 `.env`에 직접 지정한 값을 사용합니다.

- 관리자: `admin@jukebox.local`
- 학생: `student@jukebox.local`

비밀번호 원문은 데이터베이스에 저장하지 않습니다. Argon2로 만든 해시만 저장하므로, 데이터베이스를 보더라도 원래 비밀번호가 그대로 노출되지 않습니다.

## STEP 04가 동작하는 순서

자세한 보안 원리와 확인 항목은 [`STEP 04 로그인·권한 검증 안내`](docs/step-04-auth-verification.md)에서 확인할 수 있습니다.

1. 사용자가 이메일과 비밀번호를 입력합니다.
2. 서버가 저장된 Argon2 해시와 비밀번호를 비교합니다.
3. 성공하면 서버가 서명된 세션 쿠키를 브라우저에 보냅니다.
4. 이후 요청마다 서버가 세션의 사용자와 역할을 다시 확인합니다.
5. 학생은 플레이어 상태를 볼 수 있지만 재생·볼륨 제어는 할 수 없습니다.
6. 관리자의 변경 요청에는 CSRF 토큰이 필요하며, 누가 무엇을 변경했는지 감사 로그로 남깁니다.

세션 쿠키는 출입증, 역할은 출입증에 적힌 권한이라고 생각하면 쉽습니다. CSRF 토큰은 다른 사이트가 사용자를 속여 버튼을 누르게 하는 요청을 막는 추가 확인표입니다.

## STEP 05가 동작하는 순서

1. 학생이 로그인하면 `/student` 신청곡 화면으로 이동합니다.
2. YouTube 주소, 곡 제목, 가수·채널과 선택 메모를 입력합니다.
3. 서버가 공식 YouTube 주소인지 확인하고 11자리 영상 ID를 추출합니다.
4. 같은 영상은 하나의 `tracks` 곡 정보로 관리하고, 학생의 신청은 `requests`에 따로 저장합니다.
5. 같은 학생이 같은 영상을 다시 신청하면 중복임을 알려줍니다.
6. 학생은 `/api/requests/me`를 통해 본인의 신청 내역만 볼 수 있습니다.

`Track`은 도서관의 책 정보, `SongRequest`는 “누가 그 책을 신청했는지” 적은 신청서라고 생각하면 쉽습니다. YouTube 주소는 검색·식별·검토에만 사용하며 이 단계에서는 음원을 내려받지 않습니다.

## STEP 06이 동작하는 순서

1. 관리자가 `/admin`의 신청곡 승인함을 엽니다.
2. `GET /api/requests`가 신청자와 곡 정보를 불러옵니다.
3. 관리자가 승인 또는 반려를 선택합니다.
4. 반려할 때는 사유를 반드시 입력합니다.
5. `POST /api/requests/{id}/review`가 관리자 권한과 CSRF 토큰을 검사합니다.
6. 승인하면 신청은 `APPROVED`로 바뀌고 음원을 바로 받기 시작합니다. 받는 동안 곡은 `PROCESSING`, 다 받으면 `READY`입니다. 받지 못했거나 `YTDLP_ENABLED=false`이면 `PENDING_ACQUISITION`으로 남습니다.
7. 반려하면 신청은 `REJECTED`가 되고 학생 화면에 반려 사유가 표시됩니다.
8. 처리한 관리자, 처리 시각과 감사 로그를 함께 저장합니다.

상태는 결재 문서의 도장과 비슷합니다. 처음에는 `PENDING`이고 한 번 승인 또는 반려된 신청은 다시 처리할 수 없도록 서버가 막습니다.

## STEP 07이 동작하는 순서

1. 승인할 때 음원을 받지 못한 곡은 `PENDING_ACQUISITION` 상태로 `음원 등록 대기`에 남습니다. 곡 카드에 이유가 보이고, 다시 받거나 아래처럼 파일로 등록할 수 있습니다.
2. 관리자 승인함에서 MP3, OGG 또는 FLAC 파일을 선택합니다.
3. 파일을 저장하고 재생할 권리가 있다는 확인과 근거를 입력합니다.
4. `POST /api/media/upload`가 관리자 권한과 CSRF 토큰을 확인합니다.
5. 서버가 확장자, 최대 크기, 실제 오디오 구조와 재생 시간을 검사합니다.
6. SHA-256 해시로 이미 등록된 동일 파일인지 확인합니다.
7. 통과한 파일은 사용자 파일명이 아닌 `<track-id>.<확장자>`로 `MEDIA_ROOT`에 저장됩니다.
8. 곡 상태가 `READY`가 되고 파일 정보와 관리자 감사 로그가 저장됩니다.
9. 신청곡이면 `신청곡 승인` 화면에서 고른 플레이리스트에 담기고 신청곡 줄에 섭니다. 듣던 곡은 끊기지 않고, 줄에 선 곡이 차례로 나온 뒤 랜덤 재생으로 이어집니다.

`APPROVED`는 “이 신청을 받아들였다”는 뜻이고, `READY`는 “권한과 파일 검사가 끝나 실제 재생 준비가 됐다”는 뜻입니다. 두 상태는 서로 다릅니다. 이 단계는 YouTube 영상을 다운로드하거나 변환하지 않습니다.

## STEP 08이 동작하는 순서

1. `GET /api/tracks`가 파일 검사를 통과한 `READY` 곡만 보여줍니다.
2. 관리자가 `/admin`의 플레이리스트 편성 영역에서 새 목록을 만듭니다.
3. 원하는 곡을 추가하고 위·아래 버튼으로 재생 순서를 정합니다.
4. `PUT /api/playlists/{id}/items`가 순서를 1번부터 다시 저장합니다.
5. 서버는 모든 곡이 `READY`인지, 같은 곡이 중복됐는지 다시 검사합니다.
6. `POST /api/playlists/{id}/activate`로 운영에 사용할 목록을 활성화합니다.
7. 새 목록을 활성화하면 이전 활성 목록은 자동으로 비활성화됩니다.
8. 생성·편성·활성화 작업은 관리자 감사 로그에 저장됩니다.

`Playlist`는 재생 목록의 이름표이고, `PlaylistItem.position`은 각 곡 앞에 붙는 순번입니다. 화면에서 순서를 바꾸더라도 최종 검사는 항상 서버가 수행합니다.

## STEP 09가 동작하는 순서

1. 관리자가 활성 플레이리스트, 요일, 시작·종료 시간과 볼륨을 선택합니다.
2. `POST /api/schedules`가 교차 자정과 기존 스케줄 겹침을 검사합니다.
3. APScheduler가 기본 1초마다 현재 `Asia/Seoul` 시간을 확인합니다.
4. 재생 시간대에 들어오면 플레이리스트를 모의 플레이어에 싣고 지정 볼륨으로 재생합니다.
5. 서버가 시간대 중간에 재시작되어도 다음 검사에서 해당 스케줄에 합류합니다.
6. 종료 시간이 되거나 플레이리스트·스케줄이 비활성화되면 자동으로 정지합니다.
7. 시작·종료는 `playback_events`, 설정 변경은 관리자 감사 로그에 저장합니다.

스케줄은 알람시계와 비슷합니다. 데이터베이스에는 “언제 무엇을 틀지”를 저장하고, APScheduler는 주기적으로 시계를 보며 시작과 종료 명령을 실행합니다. 같은 앱을 여러 프로세스로 실행하면 명령이 중복될 수 있으므로 현재 단계에서는 Uvicorn 작업자 1개로 실행합니다.

## STEP 10이 동작하는 순서

1. 서버 시작 시 `PLAYER_BACKEND`를 읽습니다.
2. `fake`이면 메모리 속 모의 플레이어, `mpd`이면 Ubuntu의 MPD에 연결합니다.
3. 스케줄이 시작되면 DB의 플레이리스트 파일 경로를 MPD 음악 폴더 기준 상대 경로로 변환합니다.
4. MPD 음악 데이터베이스를 갱신하고 곡 순서대로 대기열에 넣습니다.
5. 기존 플레이어 API가 MPD의 재생·정지·다음 곡·볼륨을 제어합니다.
6. 대시보드는 5초마다 상태를 읽어 오른쪽 위 `운영 상태`에 `정상`이나 `재생기 연결 끊김`처럼 표시합니다. 누르면 비상 정지와 최근 기록이 펼쳐집니다.
7. 연결 실패 시 제어 API는 `503`, 자동 스케줄은 `FAILED` 재생 이력을 남깁니다.

애플리케이션은 리모컨이고 MPD는 실제 오디오 장치를 다루는 재생기라고 생각하면 쉽습니다. [`Ubuntu MPD 연결 안내`](docs/ubuntu-mpd-setup.md)를 따라 장비를 준비하세요. `MEDIA_ROOT`와 `MPD_MUSIC_ROOT`는 반드시 같은 폴더를 가리켜야 합니다.

`GET /health/live`는 웹 프로세스가 살아 있는지만 확인합니다. `GET /health/ready`는 PostgreSQL 연결까지 성공해야 `200`을 반환합니다. DB가 연결되지 않으면 안전하게 `503`을 반환합니다.

GitHub Actions에서는 별도의 PostgreSQL 18.6 서비스를 실행하여 마이그레이션과 예시 데이터 생성을 실제 PostgreSQL에서도 자동 검증합니다.

## 안전한 저장소 사용 원칙

- 비밀번호, API 키, 데이터베이스 접속정보를 커밋하지 않습니다.
- 음악 파일과 데이터베이스 덤프를 커밋하지 않습니다.
- YouTube URL은 곡 검색·식별·검토 용도로 사용합니다.
- 실제 음원은 사용 권한이 확인된 파일만 등록합니다.

## 다음 단계

STEP 11에서는 서버·MPD·오디오 장치 장애 상태와 운영 기록을 한 화면에서 확인하도록 개선합니다.
