/* 관리자 화면 (ui.js 의 makeText · makeCover · formatTime 등을 씀) */

const stateLabels = {
  stopped: ["정지", "is-muted"],
  playing: ["재생 중", "is-success"],
  paused: ["일시정지", "is-warning"],
};

const csrfToken = document.querySelector('meta[name="csrf-token"]').content;

const elements = {
  alert: document.querySelector("#alert"),
  appMain: document.querySelector(".app-main"),
  nowHero: document.querySelector("#now-hero"),
  queue: document.querySelector("#current-queue"),
  queueSource: document.querySelector("#queue-source"),
  queuePosition: document.querySelector("#queue-position"),
  queueCount: document.querySelector("#queue-count"),
  volume: document.querySelector("#volume"),
  volumeNumber: document.querySelector("#volume-number"),
  muteButton: document.querySelector("#mute-button"),
  logoutButton: document.querySelector("#logout-button"),
  pendingUserList: document.querySelector("#pending-user-list"),
  userRefreshButton: document.querySelector("#user-refresh-button"),
  reviewFilters: document.querySelector("#review-filters"),
  reviewList: document.querySelector("#review-list"),
  autoPlaylist: document.querySelector("#auto-playlist"),
  reviewRefreshButton: document.querySelector("#review-refresh-button"),
  mediaLibraryList: document.querySelector("#media-library-list"),
  mediaRefreshButton: document.querySelector("#media-refresh-button"),
  directUploadPanel: document.querySelector("#direct-upload-panel"),
  directUploadForm: document.querySelector("#direct-upload-form"),
  directTitle: document.querySelector("#direct-title"),
  directArtist: document.querySelector("#direct-artist"),
  directFile: document.querySelector("#direct-file"),
  directApplyLoudnorm: document.querySelector("#direct-apply-loudnorm"),
  directUploadSubmit: document.querySelector("#direct-upload-submit"),
  directYtDlpForm: document.querySelector("#direct-ytdlp-form"),
  directYtDlpUrl: document.querySelector("#direct-ytdlp-url"),
  directYtDlpTitle: document.querySelector("#direct-ytdlp-title"),
  directYtDlpArtist: document.querySelector("#direct-ytdlp-artist"),
  directYtDlpApplyLoudnorm: document.querySelector("#direct-ytdlp-apply-loudnorm"),
  directYtDlpSubmit: document.querySelector("#direct-ytdlp-submit"),
  playlistCards: document.querySelector("#playlist-cards"),
  playlistCreateForm: document.querySelector("#playlist-create-form"),
  playlistCreateCancel: document.querySelector("#playlist-create-cancel"),
  playlistName: document.querySelector("#playlist-name"),
  playlistDescription: document.querySelector("#playlist-description"),
  playlistHeroCover: document.querySelector("#playlist-hero-cover"),
  playlistHeroTitle: document.querySelector("#playlist-hero-title"),
  playlistHeroDesc: document.querySelector("#playlist-hero-desc"),
  playlistActiveBadge: document.querySelector("#playlist-active-badge"),
  playlistQueue: document.querySelector("#playlist-queue"),
  playlistSaveButton: document.querySelector("#playlist-save-button"),
  playlistActivateButton: document.querySelector("#playlist-activate-button"),
  playlistPlayButton: document.querySelector("#playlist-play-button"),
  playlistDirtyBadge: document.querySelector("#playlist-dirty-badge"),
  playlistDuration: document.querySelector("#playlist-duration"),
  playlistEditButton: document.querySelector("#playlist-edit-button"),
  playlistDeleteButton: document.querySelector("#playlist-delete-button"),
  playlistRefreshButton: document.querySelector("#playlist-refresh-button"),
  readyTrackList: document.querySelector("#ready-track-list"),
  readyTrackSearch: document.querySelector("#ready-track-search"),
  readyTrackCount: document.querySelector("#ready-track-count"),
  scheduleCreateForm: document.querySelector("#schedule-create-form"),
  scheduleName: document.querySelector("#schedule-name"),
  schedulePlaylist: document.querySelector("#schedule-playlist"),
  scheduleStart: document.querySelector("#schedule-start"),
  scheduleEnd: document.querySelector("#schedule-end"),
  scheduleVolume: document.querySelector("#schedule-volume"),
  scheduleList: document.querySelector("#schedule-list"),
  scheduleRefreshButton: document.querySelector("#schedule-refresh-button"),
  playlistShuffleButton: document.querySelector("#playlist-shuffle-button"),
  modeButtons: document.querySelectorAll("[data-mode]"),
  libraryButtons: document.querySelectorAll("[data-library]"),
};

let reviewItems = [];
let activeReviewFilter = "all";
let readyTracks = [];
let playlists = [];
let selectedPlaylistId = null;
let editingTrackIds = [];
let autoPlaylist = null;
let schedules = [];
let mediaItems = null;
let lastPlayerState = null;
let highlightTrackId = null;

/* 신청곡에서 알게 된 곡별 YouTube 영상 번호 → 라이브러리 · 플레이리스트에서도 썸네일로 씀 */
const thumbByTrack = new Map();

/* ---------- 재생 상태 ---------- */

function bindText(name, value) {
  document.querySelectorAll(`[data-bind="${name}"]`).forEach((element) => {
    element.textContent = value;
  });
}

/* 재생기가 알려 준 시간이 그대로면 소리가 안 나가는 중이므로 화면만 앞서 가지 않음 */
let progressSample = null;
let progressStalled = false;

function restartProgressCheck() {
  progressSample = null;
  progressStalled = false;
}

function checkProgress(state) {
  const key = `${state.queue_version}:${state.current_index}:${state.progress_seconds}`;
  if (state.playback_state !== "playing") {
    progressSample = null;
  } else if (progressSample?.key !== key) {
    progressSample = { key, at: performance.now() };
  }
  progressStalled = Boolean(progressSample) && performance.now() - progressSample.at > 4000;
}

function renderProgress(elapsedSeconds, durationSeconds) {
  bindText("elapsed", formatTime(elapsedSeconds));
  bindText("duration", formatTime(durationSeconds));
  const progress = durationSeconds
    ? Math.min(100, (elapsedSeconds / durationSeconds) * 100)
    : 0;
  document.querySelectorAll('[data-bind="progress"]').forEach((bar) => {
    bar.style.width = `${progress}%`;
  });
}

/* 재생기 곡 정보 → 곡 번호 (MPD 는 파일 이름이 곡 번호) */
function playerTrackId(track) {
  if (track?.id) return String(track.id);
  const path = String(track?.media_path || "");
  return path.split(/[\\/]/).pop().replace(/\.[^.]+$/, "") || null;
}

/* 5초마다 상태를 다시 받아도 곡이 바뀔 때만 그림을 다시 그림 */
function paintCoverOnce(element, track) {
  const videoId = thumbByTrack.get(playerTrackId(track)) || null;
  const key = `${track?.title || ""}|${videoId || ""}`;
  if (element.dataset.key === key) return;
  element.dataset.key = key;
  paintCover(element, track?.title, videoId);
}

function renderVolumeFill() {
  // 숫자를 적는 중에는 5초마다 오는 새 상태가 덮어쓰지 않게 함
  if (document.activeElement !== elements.volumeNumber) elements.volumeNumber.value = elements.volume.value;
  elements.volume.style.setProperty("--fill", `${elements.volume.value}%`);
}

const repeatModeLabels = { off: "반복 끔", all: "전체 반복", one: "한 곡 반복" };

const nextRepeatMode = { off: "all", all: "one", one: "off" };
let changingMode = false;
let queueVersion = null;
let queueRequest = 0;
let queueSnapshot = null;
let queueDisplayKey = "";

function renderPlaybackOptions(state) {
  const repeat = state.repeat_mode || "off";
  for (const button of elements.modeButtons) {
    const shuffle = button.dataset.mode === "shuffle";
    const active = shuffle ? state.shuffle : repeat !== "off";
    const label = shuffle
      ? (state.shuffle ? "셔플 끄기 · 순차 재생" : "셔플 켜기")
      : `${repeatModeLabels[repeat]} · ${repeatModeLabels[nextRepeatMode[repeat]]}으로 전환`;
    button.classList.toggle("is-on", active);
    button.title = label;
    button.setAttribute("aria-label", shuffle ? "랜덤 셔플" : label);
    button.disabled = changingMode;
    if (shuffle) button.setAttribute("aria-pressed", String(active));
    else button.querySelector("i").className = repeat === "one" ? "bi bi-repeat-1" : "bi bi-repeat";
  }
  const description = document.querySelector("#mode-description");
  const summary = `${state.shuffle ? "랜덤 셔플" : "순차 재생"} · ${repeatModeLabels[repeat]}`;
  if (description.textContent !== summary) description.textContent = summary;
}

function renderQueue(state) {
  const { current_index: current, next_index: next, queue_length: count } = state;
  document.querySelectorAll('[data-action="previous"], [data-action="next"]').forEach((button) => {
    button.disabled = !count;
  });
  elements.queueCount.textContent = `${count}곡`;
  elements.queuePosition.textContent = state.shuffle && count ? "셔플" : Number.isInteger(current) ? `${current + 1} / ${count}` : "";
  const version = `${state.backend}:${state.queue_version}:${count}`;
  if (queueVersion !== version) {
    queueVersion = version;
    queueDisplayKey = "";
    queueSnapshot = null;
    const ticket = ++queueRequest;
    elements.queueSource.textContent = count ? "재생 목록" : "선택한 곡 없음";
    if (!count) {
      elements.queue.replaceChildren(makeEmpty("music-note-list", "전체 재생을 누르거나 라이브러리에서 곡을 골라 주세요."));
      return;
    }
    elements.queue.textContent = "대기열을 불러오는 중…";
    request("/api/player/queue", { silent: true }).then((snapshot) => {
      if (ticket !== queueRequest) return;
      queueSnapshot = snapshot;
      elements.queueSource.textContent = snapshot.name;
      for (const item of snapshot.items) {
        if (item.youtube_video_id) thumbByTrack.set(String(item.id), item.youtube_video_id);
      }
      document.querySelectorAll('[data-cover="current"]').forEach((cover) => {
        paintCoverOnce(cover, lastPlayerState.current_track);
      });
      renderQueue(lastPlayerState);
    }).catch(() => {
      if (ticket !== queueRequest) return;
      queueVersion = null;
      elements.queue.textContent = "대기열을 불러오지 못했습니다. 잠시 후 다시 시도합니다.";
    });
    return;
  }
  if (!queueSnapshot) return;
  const key = `${current}:${next}:${state.playback_state}:${state.repeat_mode}:${state.shuffle}:${JSON.stringify(dislikeCounts)}`;
  if (key === queueDisplayKey) return;
  queueDisplayKey = key;
  elements.queue.classList.toggle("is-shuffled", state.shuffle);
  const waiting = queueSnapshot.items
    .map((track, index) => ({ index, priority: track.request_priority }))
    .filter((item) => item.priority > 0 && item.index !== current)
    .sort((a, b) => b.priority - a.priority)
    .map((item) => item.index);
  const rows = queueSnapshot.items.map((track, index) => {
    const row = makeRow();
    const rank = makeText("span", "track-rank", String(index + 1));
    if (index === current) {
      row.setAttribute("aria-current", "true");
      rank.replaceChildren(makeIcon(state.playback_state === "playing" ? "soundwave" : "music-note-beamed"));
    }
    const main = makeTrackMain(track.title, track.artist);
    const dislikes = dislikeCounts[track.id];
    if (dislikes) main.querySelector(".track-sub").prepend(makeDislikeCount(dislikes), " · ");
    row.append(rank, makeCover(track.title, thumbByTrack.get(String(track.id)), "sm"), main);
    if (waiting.includes(index)) row.append(makeText("span", "queue-request", `신청곡 ${waiting.indexOf(index) + 1}`));
    if (index === next) row.append(makeText("span", "queue-next", next === current ? "다시 재생" : "다음 곡"));
    const started = index === current && state.playback_state !== "stopped";
    // 셔플이나 전체 반복이면 앞에 있는 곡도 다시 나올 수 있음
    const played = index < current && !state.shuffle && state.repeat_mode !== "all";
    const actions = makeText("div", "queue-actions", "");
    if (!started && !played) actions.append(makeQueueTakeOut(track));
    actions.append(makeQueueDelete(track));
    row.append(
      makeText("span", "track-meta", track.duration_seconds ? formatTime(track.duration_seconds) : "—"),
      actions,
    );
    return row;
  });
  // MPD only reveals the next shuffled song. Requests play first, and the remaining
  // rows stay in library order.
  if (state.shuffle && rows[current]) {
    const first = [current, ...waiting];
    if (rows[next] && !first.includes(next)) first.push(next);
    const others = rows.filter((_, index) => !first.includes(index));
    const divider = waiting.length && others.length
      ? [makeText("p", "queue-divider", "신청곡이 다 나오면 아래 곡이 랜덤으로 나와요")]
      : [];
    elements.queue.replaceChildren(...first.map((index) => rows[index]), ...divider, ...others);
    elements.queue.scrollTop = 0;
  } else {
    elements.queue.replaceChildren(...rows);
  }
  if (rows[current] && !state.shuffle) {
    const offset = rows[current].getBoundingClientRect().top - elements.queue.getBoundingClientRect().top;
    if (offset < 0 || offset + rows[current].offsetHeight > elements.queue.clientHeight) {
      elements.queue.scrollTop += offset - rows[current].offsetHeight;
    }
  }
}

/* 아쉬워요 개수는 관리자에게만 옴. 재생 버튼을 누른 응답에는 없어서 마지막 값을 기억해 둠 */
let dislikeCounts = {};

function makeDislikeCount(count) {
  const label = makeText("span", "dislike-count", "");
  label.append(makeIcon("heartbreak-fill", "me-1"), `아쉬워요 ${count}`);
  return label;
}

/* 이번 대기열에서만 빼기: 플레이리스트와 라이브러리에는 그대로 남음 */
function makeQueueTakeOut(track) {
  const button = makeButton(
    "btn btn-sm btn-ghost queue-take-out", "dash-circle", "대기열에서 빼기",
    `'${track.title}' 이번 대기열에서 빼기 · 플레이리스트에는 남아요`,
  );
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      render(await request(`/api/player/queue/${encodeURIComponent(track.id)}/take-out`, { method: "POST" }));
      showNotice(`'${track.title}' 노래를 이번 대기열에서 뺐어요. 플레이리스트에는 그대로 있어요.`);
    } catch (error) {
      // 서버에 닿지 못하면 브라우저가 영어 오류를 주므로 바꿔서 알림
      showError(error instanceof TypeError
        ? new Error("서버에 연결하지 못했어요. 연결되면 다시 빼 주세요.") : error);
      button.disabled = false;
    }
  });
  return button;
}

function makeQueueDelete(track) {
  const button = makeButton("btn btn-sm btn-ghost queue-delete", "trash3", "삭제", `'${track.title}' 모든 플레이리스트에서 삭제`);
  button.addEventListener("click", async () => {
    if (!window.confirm(`'${track.title}' 노래를 삭제할까요?\n\n지금 재생과 모든 플레이리스트에서 빠져요.\n실수로 지웠으면 「음원 라이브러리」에서 다시 넣을 수 있어요.`)) return;
    button.disabled = true;
    try {
      render(await request(`/api/player/queue/${encodeURIComponent(track.id)}`, { method: "DELETE" }));
      showNotice(`'${track.title}' 노래를 삭제했어요.`);
      await Promise.all([loadMediaLibrary(), loadReviewList(), reloadPlaylistsKeepingEdits()]);
    } catch (error) {
      showError(error);
      button.disabled = false;
    }
  });
  return button;
}

function render(state) {
  lastPlayerState = {
    ...state,
    current_track: { ...state.current_track },
  };
  if (state.dislike_counts) dislikeCounts = state.dislike_counts;
  renderOperations();

  const playing = state.playback_state === "playing";
  const [label, tone] = progressStalled
    ? ["소리 확인 필요", "is-warning"]
    : stateLabels[state.playback_state] || stateLabels.stopped;
  document.querySelectorAll('[data-bind="state"]').forEach((pill) => {
    pill.classList.remove("is-muted", "is-success", "is-warning");
    pill.classList.add(tone);
    pill.textContent = label;
  });
  document.body.classList.toggle("is-playing", playing);
  document.querySelectorAll('[data-role="play-toggle"]').forEach((button) => {
    button.dataset.action = playing ? "pause" : "play";
    button.setAttribute("aria-label", playing ? "일시정지" : "재생");
    button.title = playing ? "일시정지" : "재생";
    button.querySelector(".bi").className = `bi ${playing ? "bi-pause-fill" : "bi-play-fill"}`;
  });

  const current = state.current_track;
  bindText("track-title", current.title);
  bindText("track-artist", state.queue_length ? current.artist : "라이브러리에서 곡을 선택해 주세요.");
  document.querySelectorAll('[data-cover="current"]').forEach((cover) => paintCoverOnce(cover, current));
  setCoverColors(elements.nowHero, current.title);
  renderQueue(state);
  renderProgress(state.progress_seconds, current.duration_seconds);
  renderPlaybackOptions(state);

  elements.volume.value = state.volume;
  renderVolumeFill();
  const muteLabel = state.muted ? "음소거 해제" : "음소거";
  elements.muteButton.setAttribute("aria-pressed", String(state.muted));
  elements.muteButton.setAttribute("aria-label", muteLabel);
  elements.muteButton.title = muteLabel;
  elements.muteButton.querySelector(".bi").className = `bi ${
    state.muted ? "bi-volume-mute-fill text-danger" : state.volume === 0 ? "bi-volume-off-fill" : "bi-volume-up-fill"
  }`;
}

/* ---------- 알림 · 요청 ---------- */

let noticeTimer = null;

function clearNotice() {
  if (noticeTimer) {
    window.clearTimeout(noticeTimer);
    noticeTimer = null;
  }
  elements.alert.classList.add("d-none");
}

function showNotice(message, type = "success") {
  clearNotice();
  elements.alert.className = `alert alert-${type}`;
  elements.alert.textContent = message;
  if (type === "success") {
    noticeTimer = window.setTimeout(() => {
      elements.alert.classList.add("d-none");
      noticeTimer = null;
    }, 4500);
  }
}

function showError(error) {
  showNotice(`요청 처리에 실패했습니다: ${error.message}`, "danger");
}

function extractErrorMessage(payload, statusCode) {
  if (typeof payload?.detail === "string" && payload.detail.trim()) {
    return payload.detail;
  }
  if (Array.isArray(payload?.detail) && payload.detail.length) {
    return payload.detail
      .map((item) => item?.msg || JSON.stringify(item))
      .join(", ");
  }
  return `HTTP ${statusCode}`;
}

async function request(url, options = {}) {
  const { silent = false, ...fetchOptions } = options;
  if (!silent) {
    clearNotice();
  }
  const isFormData = fetchOptions.body instanceof FormData;
  const response = await fetch(url, {
    ...fetchOptions,
    headers: {
      ...(!isFormData ? { "Content-Type": "application/json" } : {}),
      ...(fetchOptions.method && fetchOptions.method !== "GET" ? { "X-CSRF-Token": csrfToken } : {}),
      ...fetchOptions.headers,
    },
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw Object.assign(
      new Error(extractErrorMessage(payload, response.status)), { status: response.status },
    );
  }
  if (response.status === 204) return null;
  return response.json();
}

/* ---------- 공용 조각 ---------- */

function makeLink(href, text) {
  const link = document.createElement("a");
  link.href = href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.className = "item-link";
  link.append(makeIcon("youtube"), makeText("span", "", text));
  return link;
}

function makeNote(icon, text, tone = "") {
  const note = makeText("p", `item-note${tone ? ` is-${tone}` : ""}`, "");
  note.append(makeIcon(icon), text);
  return note;
}

function makeTrackMain(title, sub, extra = null) {
  const main = document.createElement("div");
  main.className = "track-main";
  main.append(makeText("p", "track-title", title), makeText("p", "track-sub", sub));
  if (extra) main.append(extra);
  return main;
}

function makeRow(className = "") {
  const row = document.createElement("div");
  row.className = `track-row${className ? ` ${className}` : ""}`;
  return row;
}

function updateTabBadge(tabName, count) {
  const badge = document.querySelector(`[data-tab-badge="${tabName}"]`);
  if (!badge) return;
  badge.textContent = String(count);
  badge.classList.toggle("d-none", count <= 0);
}

/* ---------- 가입 승인 ---------- */

function renderPendingUsers(users) {
  updateTabBadge("users", users.length);
  if (!users.length) {
    elements.pendingUserList.replaceChildren(makeEmpty("person-check", "승인 대기 중인 학생이 없어요."));
    return;
  }
  elements.pendingUserList.replaceChildren(...users.map((user) => {
    const card = document.createElement("article");
    card.className = "track-card";
    const row = makeRow();
    const approve = makeButton("btn btn-sm btn-success", "check-lg", "가입 승인");
    const reject = makeButton("btn btn-sm btn-outline-danger", "x-lg", "가입 반려");
    const setBusy = (busy) => {
      approve.disabled = busy;
      reject.disabled = busy;
    };
    approve.addEventListener("click", async () => {
      setBusy(true);
      try {
        await request("/api/users/" + user.id + "/approve", { method: "POST" });
        await Promise.all([loadPendingUsers(), loadStudents()]);
      } catch (error) {
        showError(error);
        setBusy(false);
      }
    });
    reject.addEventListener("click", async () => {
      const reason = window.prompt("반려 사유를 입력해 주세요.");
      if (reason === null) return;
      const normalizedReason = reason.trim();
      if (!normalizedReason) {
        showError(new Error("반려 사유를 입력해 주세요."));
        return;
      }
      setBusy(true);
      try {
        await request("/api/users/" + user.id + "/reject", {
          method: "POST",
          body: JSON.stringify({ reason: normalizedReason }),
        });
        await loadPendingUsers();
      } catch (error) {
        showError(error);
        setBusy(false);
      }
    });
    row.append(makeAvatar(user.name), makeTrackMain(user.name, user.email), approve, reject);
    card.append(row);
    return card;
  }));
}

async function loadPendingUsers() {
  try {
    renderPendingUsers(await request("/api/users/pending"));
  } catch (error) {
    showError(error);
  }
}

/* ---------- 학생 비밀번호 초기화 ---------- */

const studentSearch = document.querySelector("#student-search");
const studentList = document.querySelector("#student-list");
const resetDialog = document.querySelector("#reset-dialog");
const resetValue = document.querySelector("#reset-value");
const resetHeading = document.querySelector("#reset-heading");
const resetDescription = document.querySelector("#reset-description");
const issueReset = document.querySelector("#issue-reset");
const closeReset = document.querySelector("#close-reset");
const copyReset = document.querySelector("#copy-reset");
let students = [];
let resetTarget = null;
let resetTimer = null;

function renderStudents() {
  const query = studentSearch.value.trim().toLowerCase();
  const matches = students.filter((user) => (user.name + " " + user.email).toLowerCase().includes(query));
  if (!matches.length) {
    studentList.replaceChildren(makeEmpty("person", query ? "일치하는 학생이 없어요." : "승인된 학생이 없어요."));
    return;
  }
  studentList.replaceChildren(...matches.map((user) => {
    const row = makeRow();
    const button = makeButton("btn btn-sm btn-outline-light", "key", "비밀번호 초기화");
    button.setAttribute("aria-label", user.name + " 비밀번호 초기화");
    button.addEventListener("click", () => {
      resetTarget = user.id;
      resetHeading.textContent = "비밀번호를 초기화할까요?";
      document.querySelector("#reset-target").textContent = user.name + " · " + user.email;
      resetDescription.textContent = "이 학생의 모든 기기에서 로그인이 풀리고 기존 비밀번호와 이전 코드를 쓸 수 없게 됩니다. 본인을 확인한 뒤 발급해 주세요.";
      issueReset.hidden = false;
      copyReset.hidden = true;
      closeReset.textContent = "취소";
      resetDialog.showModal();
    });
    row.append(makeAvatar(user.name), makeTrackMain(user.name, user.email), button);
    return row;
  }));
}

async function loadStudents() {
  try {
    students = await request("/api/users/students", { silent: true });
    renderStudents();
  } catch (error) {
    showError(error);
  }
}

studentSearch.addEventListener("input", renderStudents);
closeReset.addEventListener("click", dismissReset);
resetDialog.addEventListener("cancel", (event) => {
  event.preventDefault();
  if (!issueReset.disabled) dismissReset();
});
function dismissReset() {
  clearTimeout(resetTimer);
  resetValue.value = "";
  document.querySelector("#issued-code").hidden = true;
  copyReset.hidden = true;
  resetTarget = null;
  resetDialog.close();
}
window.addEventListener("pagehide", dismissReset);

issueReset.addEventListener("click", async () => {
  if (!resetTarget || issueReset.disabled) return;
  issueReset.disabled = closeReset.disabled = true;
  try {
    const result = await request("/api/users/" + resetTarget + "/password-reset", { method: "POST" });
    if (!resetDialog.open) return;
    resetHeading.textContent = "일회용 코드를 발급했어요";
    resetDescription.textContent = "학생에게 개인적으로 전달해 주세요. 로그인 화면의 ‘비밀번호를 잊으셨나요?’에서 새 비밀번호를 정할 수 있어요. 이 창을 닫으면 코드를 다시 볼 수 없어요.";
    resetValue.value = result.code;
    document.querySelector("#issued-code").hidden = false;
    const expiry = new Date(result.expires_at);
    document.querySelector("#reset-expiry").textContent =
      expiry.toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit" }) + "까지 유효 · 15분 이내 한 번만 사용";
    issueReset.hidden = true;
    closeReset.textContent = "닫기";
    copyReset.hidden = false;
    copyReset.textContent = "코드 복사";
    copyReset.focus();
    resetTimer = setTimeout(dismissReset, 15 * 60 * 1000);
  } catch (error) {
    dismissReset();
    showError(error);
  } finally {
    issueReset.disabled = closeReset.disabled = false;
  }
});

copyReset.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(resetValue.value);
    copyReset.textContent = "복사 완료";
  } catch {
    resetValue.select();
    copyReset.textContent = "직접 복사해 주세요";
  }
});

/* ---------- 신청곡 승인 ---------- */

const reviewStatusLabels = {
  PENDING: "승인 대기",
  APPROVED: "승인",
  REJECTED: "반려",
};

function isDownloading(item) {
  return item.status === "APPROVED" && item.media_status === "PROCESSING";
}

function matchesReviewFilter(item, filter) {
  if (filter === "pending") return item.status === "PENDING";
  if (filter === "downloading") return isDownloading(item);
  if (filter === "needs_media") {
    return item.status === "APPROVED" && item.media_status !== "READY" && !isDownloading(item);
  }
  if (filter === "removed") return item.taken_off;
  if (filter === "done") return !item.taken_off && (item.status === "REJECTED" || item.media_status === "READY");
  return true;
}

function updateReviewFilterCounts() {
  const labels = {
    all: "전체",
    pending: "승인 대기",
    downloading: "음원 받는 중",
    needs_media: "음원 등록 대기",
    done: "완료·반려",
    removed: "빠진 노래",
  };
  const actionNeededCount = reviewItems.filter(
    (item) => matchesReviewFilter(item, "pending") || matchesReviewFilter(item, "needs_media"),
  ).length;
  updateTabBadge("requests", actionNeededCount);
  elements.reviewFilters.querySelectorAll("[data-review-filter]").forEach((button) => {
    const key = button.dataset.reviewFilter;
    const count = reviewItems.filter((item) => matchesReviewFilter(item, key)).length;
    button.textContent = `${labels[key]} ${count}`;
    button.classList.toggle("is-active", key === activeReviewFilter);
  });
}

/* 바뀌지 않은 카드는 다시 만들지 않아서, 쓰던 반려 사유나 골라 둔 파일이 남음 */
const reviewCards = new Map();

function renderReviewList(items = reviewItems) {
  reviewItems = items;
  let learnedThumb = false;
  reviewItems.forEach((item) => {
    if (item.youtube_video_id && thumbByTrack.get(item.track_id) !== item.youtube_video_id) {
      thumbByTrack.set(item.track_id, item.youtube_video_id);
      learnedThumb = true;
    }
  });
  if (learnedThumb) {
    if (lastPlayerState) render(lastPlayerState);
    if (mediaItems) renderMediaLibrary();
    renderPlaylistEditor();
  }

  updateReviewFilterCounts();
  const filtered = reviewItems.filter((item) => matchesReviewFilter(item, activeReviewFilter));
  if (!filtered.length) {
    elements.reviewList.replaceChildren(makeEmpty(
      "inbox",
      reviewItems.length ? "선택한 조건에 해당하는 신청곡이 없어요." : "아직 접수된 신청곡이 없어요.",
    ));
    return;
  }

  const focused = document.activeElement;
  elements.reviewList.replaceChildren(...filtered.map((item) => {
    const content = JSON.stringify(item);
    const known = reviewCards.get(item.id);
    if (known?.content === content) return known.card;

    const card = document.createElement("article");
    card.className = "track-card";
    reviewCards.set(item.id, { content, card });

    const requesterText = item.request_count > 1
      ? `${item.request_count}명 신청 · ${item.requesters.map((requester) => requester.name).join(", ")}`
      : `${item.requester_name} · ${item.requester_email}`;
    const requesters = makeText("p", "item-meta mb-0 mt-1", "");
    requesters.append(makeIcon("people-fill", "me-1"), requesterText);
    if (item.like_count) {
      requesters.append(" · ", makeIcon("heart-fill", "text-danger me-1"), `좋아요 ${item.like_count}`);
    }
    if (item.dislike_count) requesters.append(" · ", makeDislikeCount(item.dislike_count));

    const row = makeRow();
    row.append(
      makeCover(item.title, item.youtube_video_id, "lg"),
      makeTrackMain(item.title, item.artist_or_channel || "가수·채널 미입력", requesters),
      item.taken_off
        ? makeStatus("빠진 노래", "is-muted")
        : makeText("span", `request-status-${item.status.toLowerCase()}`, reviewStatusLabels[item.status] || item.status),
    );
    card.append(row);

    const body = document.createElement("div");
    body.className = "track-card-body";
    const linkLine = document.createElement("div");
    linkLine.className = "mt-2";
    linkLine.append(makeLink(item.youtube_url, "YouTube에서 검토"));
    body.append(linkLine);

    if (item.comment) body.append(makeNote("chat-quote-fill", item.comment));
    if (item.taken_off) {
      row.classList.add("removed-song");
      row.append(makeRestoreButton(item));
      body.append(makeNote("info-circle", item.reject_reason));
    } else if (item.reject_reason) body.append(makeNote("x-octagon-fill", `반려 사유 · ${item.reject_reason}`, "danger"));

    if (item.status === "PENDING") {
      const approve = makeButton("btn btn-sm btn-success", "check-lg", "승인");
      const reject = makeButton("btn btn-sm btn-outline-danger", "x-lg", "반려");
      approve.addEventListener("click", async () => {
        approve.disabled = true;
        reject.disabled = true;
        await reviewRequest(item.id, "APPROVE");
        approve.disabled = false;
        reject.disabled = false;
      });
      row.append(approve, reject);

      const rejectForm = document.createElement("form");
      rejectForm.className = "inline-action-form sub-panel d-none";
      const rejectInput = document.createElement("input");
      rejectInput.type = "text";
      rejectInput.className = "form-control form-control-sm";
      rejectInput.placeholder = "반려 사유를 입력해 주세요 (학생에게 표시됩니다)";
      rejectInput.maxLength = 500;
      rejectInput.required = true;
      const rejectSubmit = makeText("button", "btn btn-sm btn-danger flex-shrink-0", "반려 확정");
      rejectSubmit.type = "submit";
      const rejectCancel = makeButton("btn btn-sm btn-ghost flex-shrink-0", "", "취소");
      rejectCancel.addEventListener("click", () => {
        rejectForm.classList.add("d-none");
        rejectForm.reset();
      });
      rejectForm.append(rejectInput, rejectSubmit, rejectCancel);
      rejectForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        const reason = rejectInput.value.trim();
        if (!reason) {
          rejectInput.focus();
          return;
        }
        rejectSubmit.disabled = true;
        try {
          await reviewRequest(item.id, "REJECT", reason);
        } finally {
          rejectSubmit.disabled = false;
        }
      });
      reject.addEventListener("click", () => {
        rejectForm.classList.toggle("d-none");
        if (!rejectForm.classList.contains("d-none")) {
          rejectInput.focus();
        }
      });
      body.append(rejectForm);
    }

    if (isDownloading(item)) {
      body.append(makeNote("hourglass-split", "음원을 받고 있어요. 여러 곡이면 차례로 받고, 이 화면을 닫아도 계속돼요."));
    } else if (item.status === "APPROVED" && item.media_status !== "READY") {
      if (item.media_error) {
        body.append(makeNote("exclamation-triangle-fill", `음원을 받지 못했어요 · ${item.media_error}`, "danger"));
      }
      if (item.youtube_url) {
        body.append(createYtDlpDownloadForm(item));
      }
      body.append(createMediaUploadForm(item));
    } else if (item.media_status === "READY") {
      const ready = makeText("p", "item-meta mt-2 mb-0 d-flex flex-wrap align-items-center gap-2", "");
      ready.append(makeStatus("재생 준비 완료", "is-success"), item.media_original_filename || "등록된 음원");
      body.append(ready);
    }
    card.append(body);
    return card;
  }));
  if (elements.reviewList.contains(focused)) focused.focus({ preventScroll: true });
}

function makeLoudnormCheck() {
  const wrapper = document.createElement("label");
  wrapper.className = "form-check small mb-0";
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.className = "form-check-input";
  checkbox.checked = true;
  wrapper.append(checkbox, makeText("span", "form-check-label ms-1", "Loudness 정규화 (-16 LUFS)"));
  return { wrapper, checkbox };
}

function createYtDlpDownloadForm(item) {
  const form = document.createElement("form");
  form.className = "sub-panel";

  const title = makeText("p", "small fw-bold mb-2", "");
  title.append(makeIcon("youtube", "text-danger me-1"), "yt-dlp로 YouTube 음원 자동 다운로드");
  const row = document.createElement("div");
  row.className = "d-flex flex-wrap align-items-center justify-content-between gap-2";
  const { wrapper, checkbox: loudnorm } = makeLoudnormCheck();
  const submit = makeButton("btn btn-sm btn-info", "download", "yt-dlp로 음원 받기");
  submit.type = "submit";
  row.append(wrapper, submit);
  form.append(title, row);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submit.disabled = true;
    submit.lastChild.textContent = "다운로드·정규화 중…";
    try {
      const result = await request("/api/media/ytdlp", {
        method: "POST",
        body: JSON.stringify({
          track_id: item.track_id,
          apply_loudnorm: loudnorm.checked,
        }),
      });
      await Promise.all([
        loadReviewList(),
        loadMediaLibrary(),
        reloadPlaylistsKeepingEdits(),
      ]);
      const normLabel = result?.loudnorm_applied ? " (Loudness 정규화 완료)" : "";
      showNotice(`'${item.title}' 음원을 yt-dlp로 내려받았습니다${normLabel}.${placedMessage(result)}`);
    } catch (error) {
      await loadReviewList();
      showError(error);
    } finally {
      submit.disabled = false;
      submit.lastChild.textContent = "yt-dlp로 음원 받기";
    }
  });
  return form;
}

function createMediaUploadForm(item) {
  const form = document.createElement("form");
  form.className = "sub-panel";

  const title = makeText("p", "small fw-bold mb-2", "");
  title.append(makeIcon("file-earmark-music", "text-info me-1"), "로컬 음원 파일 등록");
  const file = document.createElement("input");
  file.type = "file";
  file.accept = ".mp3,.ogg,.flac,audio/mpeg,audio/ogg,audio/flac";
  file.className = "form-control form-control-sm mb-2";
  file.required = true;
  file.setAttribute("aria-label", `'${item.title}' 음원 파일`);

  const row = document.createElement("div");
  row.className = "d-flex flex-wrap align-items-center justify-content-between gap-2";
  const { wrapper, checkbox: loudnorm } = makeLoudnormCheck();
  const submit = makeButton("btn btn-sm btn-primary", "upload", "음원 등록");
  submit.type = "submit";
  row.append(wrapper, submit);
  form.append(title, file, row);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submit.disabled = true;
    submit.lastChild.textContent = loudnorm.checked ? "등록·정규화 중…" : "등록 중…";
    const body = new FormData();
    body.append("track_id", item.track_id);
    body.append("apply_loudnorm", String(loudnorm.checked));
    body.append("file", file.files[0]);
    try {
      const result = await request("/api/media/upload", { method: "POST", body });
      await Promise.all([
        loadReviewList(),
        loadMediaLibrary(),
        reloadPlaylistsKeepingEdits(),
      ]);
      const normLabel = result?.loudnorm_applied ? " (Loudness 정규화 완료)" : "";
      showNotice(`'${item.title}' 음원이 등록되었습니다${normLabel}.${placedMessage(result)}`);
    } catch (error) {
      showError(error);
    } finally {
      submit.disabled = false;
      submit.lastChild.textContent = "음원 등록";
    }
  });
  return form;
}

async function loadReviewList() {
  try {
    showReviewItems(await request("/api/requests"));
  } catch (error) {
    showError(error);
  }
}

/* 승인한 곡의 음원은 서버가 받으므로, 받는 곡이 있는 동안만 끝났는지 확인 */

const DOWNLOAD_CHECK_MS = 3000;
let downloadCheckTimer = null;

function showReviewItems(items) {
  const finished = finishedDownloads(items);
  renderReviewList(items);
  scheduleDownloadCheck();
  if (finished.length) announceDownloads(finished);
}

function finishedDownloads(items) {
  const downloading = new Set(reviewItems.filter(isDownloading).map((item) => item.track_id));
  return items.filter((item) => downloading.has(item.track_id) && !isDownloading(item));
}

function scheduleDownloadCheck() {
  window.clearTimeout(downloadCheckTimer);
  downloadCheckTimer = reviewItems.some(isDownloading)
    ? window.setTimeout(checkDownloads, DOWNLOAD_CHECK_MS)
    : null;
}

async function checkDownloads() {
  try {
    const items = await request("/api/requests", { silent: true });
    if (finishedDownloads(items).length) {
      showReviewItems(items);
      return;
    }
  } catch {
    // 잠깐 연결이 끊긴 것일 수 있어 다음 차례에 다시 확인
  }
  scheduleDownloadCheck();
}

async function announceDownloads(finished) {
  await Promise.all([loadMediaLibrary(), reloadPlaylistsKeepingEdits()]);
  const failed = finished.filter((item) => item.status === "APPROVED" && item.media_status !== "READY");
  const received = finished.filter((item) => item.status === "APPROVED" && item.media_status === "READY");
  const names = (items) => items.map((item) => `'${item.title}'`).join(", ");
  if (failed.length) {
    showNotice(`${names(failed)} 음원을 받지 못해서 '음원 등록 대기'로 보냈어요. 이유는 곡 카드에서 볼 수 있어요.`, "danger");
  } else if (received.length) {
    const noPlaylist = autoPlaylist?.mode === "default" && !playlists.some((playlist) => playlist.is_active);
    showNotice(`${names(received)} 음원을 받았어요.${noPlaylist ? placedMessage(null) : ""}`);
  }
}

/* 음원이 준비된 신청곡이 저절로 담길 플레이리스트 */

function renderAutoPlaylist() {
  if (!autoPlaylist) return;
  const active = playlists.find((playlist) => playlist.is_active);
  const options = [
    ["default", active ? `기본 플레이리스트 (${active.name})` : "기본 플레이리스트 (아직 없음)"],
    ...playlists.map((playlist) => [playlist.id, playlist.name]),
    ["off", "담지 않기"],
  ];
  elements.autoPlaylist.replaceChildren(...options.map(([value, label]) => new Option(label, value)));
  elements.autoPlaylist.value = autoPlaylist.mode === "playlist" ? autoPlaylist.playlist_id : autoPlaylist.mode;
}

async function loadAutoPlaylist() {
  try {
    autoPlaylist = await request("/api/playlists/auto-add", { silent: true });
    renderAutoPlaylist();
  } catch (error) {
    showError(error);
  }
}

elements.autoPlaylist.addEventListener("change", async () => {
  const { value } = elements.autoPlaylist;
  const mode = value === "default" || value === "off" ? value : "playlist";
  elements.autoPlaylist.disabled = true;
  try {
    autoPlaylist = await request("/api/playlists/auto-add", {
      method: "PUT",
      body: JSON.stringify({ mode, playlist_id: mode === "playlist" ? value : null }),
    });
    showNotice(mode === "off"
      ? "이제 음원을 받아도 플레이리스트에 담지 않아요."
      : `이제 음원을 받으면 '${autoPlaylist.playlist_name || "기본 플레이리스트"}'에 저절로 담아요.`);
  } catch (error) {
    showError(error);
  } finally {
    elements.autoPlaylist.disabled = false;
    renderAutoPlaylist();
  }
});

function placedMessage(result) {
  const parts = [];
  if (result?.playlist_name) parts.push(`'${result.playlist_name}' 플레이리스트에 담았어요.`);
  else if (autoPlaylist && autoPlaylist.mode !== "off") parts.push("기본 플레이리스트가 없어서 담지 못했어요.");
  if (result?.in_request_line) parts.push("신청한 순서대로 먼저 나와요.");
  return parts.length ? ` ${parts.join(" ")}` : "";
}

/* 저장하지 않은 편집은 남기고, 그 사이 저절로 담긴 곡은 붙이고 삭제된 곡은 뺌 */
async function reloadPlaylistsKeepingEdits() {
  const playlistId = selectedPlaylistId;
  const savedIds = currentPlaylist()?.items.map((item) => item.id) || [];
  const edited = hasUnsavedPlaylistChanges() ? [...editingTrackIds] : null;
  await loadPlaylistBuilder(playlistId);
  if (!edited || selectedPlaylistId !== playlistId) return;
  const added = editingTrackIds.filter((id) => !savedIds.includes(id) && !edited.includes(id));
  const existing = tracksById();
  editingTrackIds = [...edited.filter((id) => existing.has(id)), ...added];
  renderPlaylistEditor();
}

async function reviewRequest(requestId, decision, rejectReason = null) {
  try {
    const reviewed = await request(`/api/requests/${requestId}/review`, {
      method: "POST",
      body: JSON.stringify({ decision, reject_reason: rejectReason }),
    });
    const ready = decision === "APPROVE" && reviewed.media_status === "READY";
    await Promise.all([
      loadReviewList(),
      loadMediaLibrary(),
      ...(ready ? [reloadPlaylistsKeepingEdits()] : []),
    ]);
    if (ready) {
      showNotice(`신청곡을 승인했습니다. 음원은 이미 있어요.${placedMessage(reviewed)}`);
    } else {
      const nextStep = reviewed.media_status === "PROCESSING"
        ? "음원을 바로 받고 있어요. 끝나면 알려 드릴게요."
        : "'음원 등록 대기'에서 yt-dlp로 받거나 파일을 등록할 수 있습니다.";
      showNotice(decision === "APPROVE" ? `신청곡을 승인했습니다. ${nextStep}` : "신청곡을 반려했습니다.");
    }
  } catch (error) {
    showError(error);
  }
}

/* ---------- 음원 라이브러리 ---------- */

const mediaStatusLabels = {
  READY: ["재생 준비 완료", "is-success"],
  PENDING_ACQUISITION: ["음원 확보 대기", "is-warning"],
  PROCESSING: ["처리 중", "is-info"],
  FAILED: ["처리 실패", "is-danger"],
  BLOCKED: ["빠진 노래", "is-muted"],
  NOT_AVAILABLE: ["음원 없음", "is-muted"],
};

function formatBytes(bytes) {
  if (bytes === null || bytes === undefined) return "파일 미등록";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function playable(item) {
  return item.status === "READY" && Boolean(item.media_filename);
}

function trackPlayButton(title, onPlay) {
  const button = makeButton("btn btn-ghost icon-btn track-play", "play-fill", "", `${title}부터 재생`);
  button.addEventListener("click", () => onPlay(button));
  return button;
}

function makeRestoreButton(item) {
  const button = makeButton(
    "btn btn-sm btn-outline-light", "arrow-counterclockwise", "다시 넣기",
    `'${item.title}' 다시 넣기`,
  );
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const result = await request(`/api/media/${item.track_id}/reinstate`, { method: "POST" });
      await Promise.all([loadReviewList(), loadMediaLibrary(), reloadPlaylistsKeepingEdits(), refreshPlayer()]);
      if (result.media_status !== "READY") {
        showNotice(`'${item.title}' 신청을 복구했어요. ‘음원 등록 대기’에서 파일을 등록해 주세요.`);
      } else {
        const details = placedMessage(result);
        showNotice(`'${item.title}' 노래를 다시 넣었어요.${details || " 음원 라이브러리에서 사용할 수 있어요."}`);
      }
    } catch (error) {
      showError(error);
      button.disabled = false;
    }
  });
  return button;
}

const libraryRemoved = document.querySelector("#library-removed");
libraryRemoved.addEventListener("click", () => {
  const active = libraryRemoved.getAttribute("aria-pressed") !== "true";
  libraryRemoved.setAttribute("aria-pressed", String(active));
  renderMediaLibrary();
});

function renderMediaLibrary() {
  const library = mediaItems || [];
  const removed = library.filter((item) => item.status === "BLOCKED");
  const onlyRemoved = libraryRemoved.getAttribute("aria-pressed") === "true";
  const items = onlyRemoved ? removed : library;
  libraryRemoved.textContent = onlyRemoved ? "전체 목록 보기" : `빠진 노래만 보기 ${removed.length}`;
  const count = library.filter(playable).length;
  document.querySelector("#library-count").textContent = `재생 가능한 음원 ${count}곡 · 전체 ${library.length}곡`;
  for (const button of elements.libraryButtons) {
    button.disabled = startingQueue || !count;
    button.hidden = onlyRemoved;
  }
  if (!items.length) {
    elements.mediaLibraryList.replaceChildren(makeEmpty("collection-play", onlyRemoved ? "목록에서 빠진 노래가 없어요." : "아직 관리 중인 음원이 없어요."));
    return;
  }
  elements.mediaLibraryList.replaceChildren(...items.map((item, index) => {
    const row = makeRow();
    if (item.status === "BLOCKED") row.classList.add("removed-song");
    const rights = item.rights_note ? makeText("p", "item-meta mb-0 mt-1 text-truncate", `권리 확인 · ${item.rights_note}`) : null;
    const file = makeText(
      "span",
      "track-meta hide-xs text-end",
      item.original_filename
        ? `${formatBytes(item.size_bytes)} · ${formatTime(item.duration_seconds || 0)}`
        : "파일 등록 대기",
    );
    if (item.original_filename) file.title = item.original_filename;
    const [statusLabel, statusTone] = mediaStatusLabels[item.status] || [item.status, "is-muted"];
    const status = makeStatus(statusLabel, statusTone);
    status.title = item.status;
    row.append(
      makeText("span", "track-rank", String(index + 1)),
      makeCover(item.title, thumbByTrack.get(item.track_id)),
      makeTrackMain(item.title, item.artist_or_channel || "가수·채널 미입력", rights),
      file,
      status,
      playable(item)
        ? trackPlayButton(item.title, (button) => playLibrary(button, item.track_id))
        : item.status === "BLOCKED" ? makeRestoreButton(item) : makeText("span", "play-slot", ""),
    );
    return row;
  }));
}

async function loadMediaLibrary() {
  try {
    mediaItems = await request("/api/media");
    renderMediaLibrary();
  } catch (error) {
    showError(error);
  }
}

/* ---------- 플레이리스트 ---------- */

function currentPlaylist() {
  return playlists.find((playlist) => playlist.id === selectedPlaylistId);
}

function tracksById() {
  return new Map([...(currentPlaylist()?.items || []), ...readyTracks].map((track) => [track.id, track]));
}

function hasUnsavedPlaylistChanges() {
  const playlist = currentPlaylist();
  if (!playlist) return false;
  const savedIds = playlist.items.map((item) => item.id);
  if (savedIds.length !== editingTrackIds.length) return true;
  return savedIds.some((id, index) => id !== editingTrackIds[index]);
}

function updatePlaylistActionState() {
  const playlist = currentPlaylist();
  const disabled = !playlist;
  const hasTracks = editingTrackIds.length > 0;
  const dirty = hasUnsavedPlaylistChanges();
  elements.playlistSaveButton.disabled = disabled || !dirty;
  elements.playlistSaveButton.hidden = !dirty;
  elements.playlistActivateButton.disabled = disabled || !hasTracks;
  elements.playlistPlayButton.disabled = startingQueue || disabled || !hasTracks;
  elements.playlistShuffleButton.disabled = elements.playlistPlayButton.disabled;
  const prefix = dirty ? "변경 내용을 저장하고 " : "";
  elements.playlistPlayButton.title = prefix + "순차 재생";
  elements.playlistShuffleButton.title = prefix + "셔플 재생";
  elements.playlistEditButton.disabled = disabled;
  elements.playlistDeleteButton.disabled = disabled;
  elements.playlistDirtyBadge.classList.toggle("d-none", !dirty);
}

function makeCollage(tracks, fallbackTitle) {
  const collage = document.createElement("div");
  fillCollage(collage, tracks, fallbackTitle);
  return collage;
}

function fillCollage(collage, tracks, fallbackTitle) {
  const covers = tracks.slice(0, 4);
  collage.className = `cover-collage${covers.length < 4 ? " is-single" : ""}`;
  collage.setAttribute("aria-hidden", "true");
  if (covers.length < 4) {
    const first = covers[0];
    collage.replaceChildren(makeCover(first?.title || fallbackTitle, first ? thumbByTrack.get(first.id) : null));
  } else {
    collage.replaceChildren(...covers.map((track) => makeCover(track.title, thumbByTrack.get(track.id))));
  }
}

function selectPlaylist(playlistId) {
  if (playlistId === selectedPlaylistId) return;
  selectedPlaylistId = playlistId;
  const playlist = currentPlaylist();
  editingTrackIds = playlist ? playlist.items.map((item) => item.id) : [];
  renderPlaylistEditor();
}

function renderPlaylistCards() {
  const byId = tracksById();
  const cards = playlists.map((playlist) => {
    const displayedTracks = playlist.id === selectedPlaylistId
      ? editingTrackIds.map((id) => byId.get(id)).filter(Boolean)
      : playlist.items;
    const displayedDuration = displayedTracks.reduce((total, track) => total + (track.duration_seconds || 0), 0);
    const card = document.createElement("div");
    card.className = `album-card${playlist.id === selectedPlaylistId ? " is-selected" : ""}`;
    card.tabIndex = 0;
    card.setAttribute("role", "button");
    card.setAttribute("aria-pressed", String(playlist.id === selectedPlaylistId));
    card.setAttribute("aria-label", `${playlist.name} 편집`);

    const art = document.createElement("div");
    art.className = "album-art-wrap";
    art.append(makeCollage(displayedTracks, playlist.name));
    if (playlist.is_active) art.append(makeText("span", "album-badge", "기본"));
    const play = makeButton("btn play-btn is-accent album-play", "play-fill", "", `${playlist.name} 지금 재생`);
    play.disabled = !displayedTracks.length;
    play.addEventListener("click", (event) => {
      event.stopPropagation();
      if (selectedPlaylistId !== playlist.id) selectPlaylist(playlist.id);
      elements.playlistPlayButton.click();
    });
    art.append(play);

    card.append(
      art,
      makeText("p", "album-name", playlist.name),
      makeText("p", "album-meta", `${displayedTracks.length}곡 · ${formatTime(displayedDuration)}`),
    );
    card.addEventListener("click", () => selectPlaylist(playlist.id));
    card.addEventListener("keydown", (event) => {
      if (event.target !== card || (event.key !== "Enter" && event.key !== " ")) return;
      event.preventDefault();
      selectPlaylist(playlist.id);
    });
    return card;
  });

  const create = document.createElement("button");
  create.type = "button";
  create.className = "album-card is-new";
  const newArt = document.createElement("div");
  newArt.className = "new-art mb-2";
  newArt.append(makeIcon("plus-lg"));
  create.append(newArt, makeText("p", "album-name", "새 플레이리스트"), makeText("p", "album-meta", "목록 만들기"));
  create.addEventListener("click", () => {
    elements.playlistCreateForm.classList.remove("d-none");
    elements.playlistName.focus();
  });

  elements.playlistCards.replaceChildren(...cards, create);
}

function renderPlaylistEditor() {
  const playlist = currentPlaylist();
  elements.playlistHeroTitle.textContent = playlist ? playlist.name : "플레이리스트를 만들어 주세요";
  elements.playlistHeroDesc.textContent = playlist
    ? playlist.description || ""
    : "위의 ＋ 카드로 새 목록을 만들 수 있어요.";
  elements.playlistActiveBadge.classList.toggle("d-none", !playlist?.is_active);
  renderPlaylistQueue();
}

function renderPlaylistQueue() {
  const byId = tracksById();
  const queueTracks = editingTrackIds.map((id) => ({ id, ...(byId.get(id) || { title: "알 수 없는 곡" }) }));
  const seconds = queueTracks.reduce((total, track) => total + (track.duration_seconds || 0), 0);
  elements.playlistDuration.textContent = `${editingTrackIds.length}곡 · 총 ${formatTime(seconds)}`;
  fillCollage(elements.playlistHeroCover, queueTracks, currentPlaylist()?.name || "♪");

  if (!editingTrackIds.length) {
    elements.playlistQueue.replaceChildren(makeEmpty(
      "music-note-list",
      currentPlaylist() ? "아직 담긴 곡이 없어요. 오른쪽에서 ＋ 로 곡을 담아 주세요." : "편집할 플레이리스트가 없어요.",
    ));
  } else {
    elements.playlistQueue.replaceChildren(...queueTracks.map((track, index) => {
      const row = makeRow();
      const up = makeButton("btn btn-ghost icon-btn btn-sm", "chevron-up", "", "위로 옮기기");
      up.disabled = index === 0;
      up.addEventListener("click", () => movePlaylistTrack(index, -1));
      const down = makeButton("btn btn-ghost icon-btn btn-sm", "chevron-down", "", "아래로 옮기기");
      down.disabled = index === editingTrackIds.length - 1;
      down.addEventListener("click", () => movePlaylistTrack(index, 1));
      const remove = makeButton("btn btn-ghost icon-btn btn-sm", "x-lg", "", "목록에서 빼기");
      remove.addEventListener("click", () => {
        editingTrackIds.splice(index, 1);
        renderPlaylistQueue();
      });
      const actions = document.createElement("div");
      actions.className = "track-actions";
      actions.append(
        trackPlayButton(track.title, (button) => playSelectedPlaylist(button, track.id)),
        up, down, remove,
      );
      row.append(
        makeText("span", "track-rank", String(index + 1)),
        makeCover(track.title, thumbByTrack.get(track.id), "sm"),
        makeTrackMain(track.title, track.artist_or_channel || "가수 미입력"),
        makeText("span", "track-meta", track.duration_seconds ? formatTime(track.duration_seconds) : ""),
        actions,
      );
      return row;
    }));
  }
  renderReadyTracks();
  renderPlaylistCards();
  updatePlaylistActionState();
}

function renderReadyTracks() {
  const query = elements.readyTrackSearch.value.trim().toLowerCase();
  elements.readyTrackCount.textContent = `${readyTracks.length}곡 준비됨`;
  const matches = readyTracks.filter((track) =>
    !query || `${track.title} ${track.artist_or_channel || ""}`.toLowerCase().includes(query));
  if (!readyTracks.length) {
    elements.readyTrackList.replaceChildren(makeEmpty("cloud-arrow-up", "재생 준비된 곡이 없어요. 아래 ‘직접 음원 등록’이나 신청곡 승인에서 음원을 준비해 주세요."));
    return;
  }
  if (!matches.length) {
    elements.readyTrackList.replaceChildren(makeEmpty("search", "찾는 곡이 없어요."));
    return;
  }
  const hasPlaylist = Boolean(currentPlaylist());
  elements.readyTrackList.replaceChildren(...matches.map((track) => {
    const included = editingTrackIds.includes(track.id);
    const row = makeRow(track.id === highlightTrackId ? "is-highlight" : "");
    row.dataset.trackId = track.id;
    const add = included
      ? makeButton("btn btn-ghost icon-btn btn-sm text-success", "check2", "", "이미 담긴 곡")
      : makeButton("btn btn-outline-light icon-btn btn-sm", "plus-lg", "", "플레이리스트에 담기");
    add.disabled = included || !hasPlaylist;
    add.addEventListener("click", () => {
      if (editingTrackIds.includes(track.id)) {
        showNotice("이미 이 플레이리스트에 들어 있는 곡입니다.", "warning");
        return;
      }
      editingTrackIds.push(track.id);
      renderPlaylistQueue();
    });
    row.append(
      makeCover(track.title, thumbByTrack.get(track.id), "sm"),
      makeTrackMain(track.title, track.artist_or_channel || "가수 미입력"),
      makeText("span", "track-meta", track.duration_seconds ? formatTime(track.duration_seconds) : ""),
      add,
    );
    return row;
  }));
}

function movePlaylistTrack(index, offset) {
  const target = index + offset;
  [editingTrackIds[index], editingTrackIds[target]] = [editingTrackIds[target], editingTrackIds[index]];
  renderPlaylistQueue();
}

function renderPlaylistSelectors(selectedId = null) {
  if (selectedId && playlists.some((item) => item.id === selectedId)) {
    selectedPlaylistId = selectedId;
  } else if (!playlists.some((item) => item.id === selectedPlaylistId)) {
    selectedPlaylistId = playlists[0]?.id ?? null;
  }
  const playlist = currentPlaylist();
  editingTrackIds = playlist ? playlist.items.map((item) => item.id) : [];
  renderPlaylistEditor();
  renderSchedulePlaylistOptions();
  renderAutoPlaylist();
}

function renderSchedulePlaylistOptions() {
  const activePlaylists = playlists.filter((playlist) => playlist.is_active && playlist.items.length);
  elements.schedulePlaylist.replaceChildren(...activePlaylists.map((playlist) => {
    const option = document.createElement("option");
    option.value = playlist.id;
    option.textContent = playlist.name;
    return option;
  }));
}

async function loadPlaylistBuilder(selectedId = null) {
  try {
    [readyTracks, playlists] = await Promise.all([
      request("/api/tracks"),
      request("/api/playlists"),
    ]);
    renderPlaylistSelectors(selectedId);
  } catch (error) {
    showError(error);
  }
}

function highlightReadyTrack(trackId) {
  if (!trackId) return;
  highlightTrackId = trackId;
  elements.readyTrackSearch.value = "";
  renderReadyTracks();
  elements.readyTrackList.querySelector(`[data-track-id="${trackId}"]`)?.scrollIntoView({ block: "nearest" });
}

elements.directUploadForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!elements.directFile.files.length) return;
  elements.directUploadSubmit.disabled = true;
  elements.directUploadSubmit.textContent = elements.directApplyLoudnorm.checked ? "정규화 중…" : "등록 중…";
  const body = new FormData();
  body.append("title", elements.directTitle.value);
  if (elements.directArtist.value.trim()) {
    body.append("artist_or_channel", elements.directArtist.value.trim());
  }
  body.append("apply_loudnorm", String(elements.directApplyLoudnorm.checked));
  body.append("file", elements.directFile.files[0]);
  try {
    const uploadedTitle = elements.directTitle.value.trim();
    const uploaded = await request("/api/media/direct-upload", {
      method: "POST",
      body,
    });
    elements.directUploadForm.reset();
    elements.directApplyLoudnorm.checked = true;
    await Promise.all([
      loadMediaLibrary(),
      loadPlaylistBuilder(selectedPlaylistId),
    ]);
    highlightReadyTrack(uploaded?.track_id);
    const normLabel = uploaded?.loudnorm_applied ? " (Loudness 정규화 완료)" : "";
    showNotice(`'${uploadedTitle}' 음원이 바로 등록되었습니다${normLabel}. 오른쪽 목록에서 ＋ 로 담을 수 있어요.`);
  } catch (error) {
    showError(error);
  } finally {
    elements.directUploadSubmit.disabled = false;
    elements.directUploadSubmit.textContent = "파일 등록";
  }
});

bindSongMetadata(
  elements.directYtDlpUrl, elements.directYtDlpTitle, elements.directYtDlpArtist,
  document.querySelector("#direct-metadata-feedback"),
);

elements.directYtDlpForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  elements.directYtDlpSubmit.disabled = true;
  elements.directYtDlpSubmit.lastChild.textContent = "다운로드 중…";
  const requestedTitle = elements.directYtDlpTitle.value.trim();
  try {
    const result = await request("/api/media/direct-ytdlp", {
      method: "POST",
      body: JSON.stringify({
        youtube_url: elements.directYtDlpUrl.value,
        title: requestedTitle,
        artist_or_channel: elements.directYtDlpArtist.value.trim() || null,
        apply_loudnorm: elements.directYtDlpApplyLoudnorm.checked,
      }),
    });
    const videoId = youtubeIdFromUrl(elements.directYtDlpUrl.value);
    if (result?.track_id && videoId) thumbByTrack.set(result.track_id, videoId);
    elements.directYtDlpForm.reset();
    elements.directYtDlpApplyLoudnorm.checked = true;
    await Promise.all([
      loadReviewList(),
      loadMediaLibrary(),
      loadPlaylistBuilder(selectedPlaylistId),
    ]);
    highlightReadyTrack(result?.track_id);
    const normLabel = result?.loudnorm_applied ? " (Loudness 정규화 완료)" : "";
    showNotice(`'${requestedTitle}' 음원을 yt-dlp로 내려받았습니다${normLabel}.`);
  } catch (error) {
    showError(error);
  } finally {
    elements.directYtDlpSubmit.disabled = false;
    elements.directYtDlpSubmit.lastChild.textContent = "yt-dlp 받기";
  }
});

elements.playlistCreateForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const created = await request("/api/playlists", {
      method: "POST",
      body: JSON.stringify({
        name: elements.playlistName.value,
        description: elements.playlistDescription.value || null,
      }),
    });
    elements.playlistCreateForm.reset();
    elements.playlistCreateForm.classList.add("d-none");
    await loadPlaylistBuilder(created.id);
    showNotice(`플레이리스트 '${created.name}'을(를) 만들었습니다.`);
  } catch (error) {
    showError(error);
  }
});

elements.playlistCreateCancel.addEventListener("click", () => {
  elements.playlistCreateForm.reset();
  elements.playlistCreateForm.classList.add("d-none");
});

elements.readyTrackSearch.addEventListener("input", renderReadyTracks);

async function savePlaylistItems(playlist) {
  const saved = await request(`/api/playlists/${playlist.id}/items`, {
    method: "PUT",
    body: JSON.stringify({ track_ids: editingTrackIds }),
  });
  Object.assign(playlist, saved);
  renderPlaylistEditor();
  renderSchedulePlaylistOptions();
}

elements.playlistSaveButton.addEventListener("click", async () => {
  const playlist = currentPlaylist();
  if (!playlist) return;
  try {
    await savePlaylistItems(playlist);
    showNotice(`'${playlist.name}' 변경 내용을 저장했습니다.`);
  } catch (error) {
    showError(error);
  }
});

elements.playlistActivateButton.addEventListener("click", async () => {
  const playlist = currentPlaylist();
  if (!playlist) return;
  try {
    if (hasUnsavedPlaylistChanges()) {
      await savePlaylistItems(playlist);
    }
    await request(`/api/playlists/${playlist.id}/activate`, { method: "POST" });
    await loadPlaylistBuilder(playlist.id);
    showNotice(`'${playlist.name}'을(를) 기본 플레이리스트로 지정했습니다.`);
  } catch (error) {
    showError(error);
  }
});

let startingQueue = false;

async function startQueue(button, url, { playlist, trackId, shuffle } = {}) {
  if (startingQueue || changingMode) return;
  startingQueue = true;
  button.disabled = true;
  const params = new URLSearchParams();
  if (trackId) params.set("track_id", trackId);
  if (shuffle !== undefined) params.set("shuffle", String(shuffle));
  for (const action of elements.libraryButtons) action.disabled = true;
  const editor = document.querySelector("#playlist-editor");
  const cards = elements.playlistCards;
  if (playlist) editor.inert = cards.inert = true;
  try {
    if (playlist && hasUnsavedPlaylistChanges()) {
      await savePlaylistItems(playlist);
    }
    const state = await request(params.size ? `${url}?${params}` : url, { method: "POST" });
    queueVersion = null;
    restartProgressCheck();
    render(state);
    showNotice(`${state.current_track.title} 재생 중`);
  } catch (error) {
    showError(error);
  } finally {
    startingQueue = false;
    button.disabled = false;
    if (playlist) editor.inert = cards.inert = false;
    updatePlaylistActionState();
    for (const action of elements.libraryButtons) action.disabled = !mediaItems?.some(playable);
  }
}

function playLibrary(button, trackId) {
  return startQueue(button, "/api/player/play-all", {
    trackId,
    shuffle: trackId || button.dataset.library === "current" ? undefined : button.dataset.library === "shuffle",
  });
}

function playSelectedPlaylist(button, trackId) {
  const playlist = currentPlaylist();
  if (!playlist) return;
  return startQueue(button, `/api/playlists/${playlist.id}/play`, {
    playlist, trackId,
    shuffle: trackId ? undefined : button === elements.playlistShuffleButton,
  });
}

for (const button of elements.libraryButtons) {
  button.addEventListener("click", () => playLibrary(button));
}
for (const button of [elements.playlistPlayButton, elements.playlistShuffleButton]) {
  button.addEventListener("click", () => playSelectedPlaylist(button));
}

const playlistMore = document.querySelector(".playlist-more");
document.addEventListener("click", (event) => {
  if (!event.target.closest(".playlist-more summary")) playlistMore.open = false;
});
playlistMore.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    playlistMore.open = false;
    playlistMore.querySelector("summary").focus();
  }
});

elements.playlistRefreshButton.addEventListener("click", () => loadPlaylistBuilder(selectedPlaylistId));

elements.playlistEditButton.addEventListener("click", async () => {
  const playlist = currentPlaylist();
  if (!playlist) return;
  const name = window.prompt("플레이리스트 이름", playlist.name);
  if (name === null || !name.trim()) return;
  const description = window.prompt("플레이리스트 설명", playlist.description || "");
  if (description === null) return;
  try {
    await request(`/api/playlists/${playlist.id}`, {
      method: "PUT",
      body: JSON.stringify({ name, description }),
    });
    await loadPlaylistBuilder(playlist.id);
  } catch (error) {
    showError(error);
  }
});

elements.playlistDeleteButton.addEventListener("click", async () => {
  const playlist = currentPlaylist();
  if (!playlist || !window.confirm(`'${playlist.name}' 목록을 삭제할까요?`)) return;
  try {
    await request(`/api/playlists/${playlist.id}`, { method: "DELETE" });
    selectedPlaylistId = null;
    await loadPlaylistBuilder();
  } catch (error) {
    showError(error);
  }
});

/* ---------- 자동 스케줄 ---------- */

const weekdayLabels = ["월", "화", "수", "목", "금", "토", "일"];

function createScheduleEditForm(schedule) {
  const form = document.createElement("form");
  form.className = "sub-panel d-none";

  const row = document.createElement("div");
  row.className = "row g-2";

  const nameCol = document.createElement("div");
  nameCol.className = "col-md-4";
  const nameLabel = makeText("label", "form-label small mb-1", "이름");
  const nameInput = document.createElement("input");
  nameInput.className = "form-control form-control-sm";
  nameInput.value = schedule.name;
  nameInput.maxLength = 200;
  nameInput.required = true;
  nameInput.id = `schedule-${schedule.id}-name`;
  nameLabel.htmlFor = nameInput.id;
  nameCol.append(nameLabel, nameInput);

  const startCol = document.createElement("div");
  startCol.className = "col-6 col-md-3";
  const startLabel = makeText("label", "form-label small mb-1", "시작");
  const startInput = document.createElement("input");
  startInput.className = "form-control form-control-sm";
  startInput.type = "time";
  startInput.value = schedule.start_time.slice(0, 5);
  startInput.required = true;
  startInput.id = `schedule-${schedule.id}-start`;
  startLabel.htmlFor = startInput.id;
  startCol.append(startLabel, startInput);

  const endCol = document.createElement("div");
  endCol.className = "col-6 col-md-3";
  const endLabel = makeText("label", "form-label small mb-1", "종료");
  const endInput = document.createElement("input");
  endInput.className = "form-control form-control-sm";
  endInput.type = "time";
  endInput.value = schedule.end_time.slice(0, 5);
  endInput.required = true;
  endInput.id = `schedule-${schedule.id}-end`;
  endLabel.htmlFor = endInput.id;
  endCol.append(endLabel, endInput);

  const volCol = document.createElement("div");
  volCol.className = "col-md-2";
  const volLabel = makeText("label", "form-label small mb-1", "볼륨");
  const volInput = document.createElement("input");
  volInput.className = "form-control form-control-sm";
  volInput.type = "number";
  volInput.min = "0";
  volInput.max = "100";
  volInput.value = String(schedule.volume);
  volInput.required = true;
  volInput.id = `schedule-${schedule.id}-volume`;
  volLabel.htmlFor = volInput.id;
  volCol.append(volLabel, volInput);

  const daysCol = document.createElement("div");
  daysCol.className = "col-12";
  const daysWrap = document.createElement("div");
  daysWrap.className = "weekday-chips";
  daysWrap.setAttribute("role", "group");
  daysWrap.setAttribute("aria-label", "요일 선택");
  const dayCheckboxes = weekdayLabels.map((label, dayIndex) => {
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.className = "btn-check";
    checkbox.autocomplete = "off";
    checkbox.id = `schedule-${schedule.id}-weekday-${dayIndex}`;
    checkbox.checked = schedule.weekdays.includes(dayIndex);
    const chip = makeText("label", "btn btn-sm btn-outline-light weekday-chip", label);
    chip.htmlFor = checkbox.id;
    daysWrap.append(checkbox, chip);
    return checkbox;
  });
  daysCol.append(makeText("span", "form-label small d-block mb-1", "요일"), daysWrap);

  const actionsCol = document.createElement("div");
  actionsCol.className = "col-12 d-flex gap-2 mt-2";
  const saveButton = makeText("button", "btn btn-sm btn-primary", "수정 저장");
  saveButton.type = "submit";
  const cancelButton = makeButton("btn btn-sm btn-ghost", "", "취소");
  cancelButton.addEventListener("click", () => form.classList.add("d-none"));
  actionsCol.append(saveButton, cancelButton);

  row.append(nameCol, startCol, endCol, volCol, daysCol, actionsCol);
  form.append(row);

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const weekdays = dayCheckboxes
      .map((checkbox, index) => (checkbox.checked ? index : -1))
      .filter((index) => index >= 0);
    if (!weekdays.length) {
      showNotice("요일을 최소 하나 이상 선택해 주세요.", "warning");
      return;
    }
    saveButton.disabled = true;
    try {
      await updateSchedule(schedule.id, {
        name: nameInput.value,
        weekdays,
        start_time: startInput.value,
        end_time: endInput.value,
        volume: Number(volInput.value),
      });
    } finally {
      saveButton.disabled = false;
    }
  });
  return form;
}

function renderSchedules() {
  if (!schedules.length) {
    elements.scheduleList.replaceChildren(makeEmpty("alarm", "등록된 스케줄이 없어요. 아래에서 새 스케줄을 추가해 주세요."));
    return;
  }
  elements.scheduleList.replaceChildren(...schedules.map((schedule) => {
    const card = document.createElement("article");
    card.className = `track-card${schedule.is_enabled ? "" : " is-disabled"}`;

    const line = document.createElement("div");
    line.className = "schedule-card";

    const clock = document.createElement("div");
    clock.className = "schedule-clock";
    const time = makeText("div", "schedule-time", `${schedule.start_time.slice(0, 5)} – ${schedule.end_time.slice(0, 5)}`);
    const days = makeText("small", "schedule-days", "");
    days.setAttribute("aria-label", `요일 ${schedule.weekdays.map((day) => weekdayLabels[day]).join(", ")}`);
    weekdayLabels.forEach((label, dayIndex) => {
      days.append(makeText("span", schedule.weekdays.includes(dayIndex) ? "is-on" : "", label));
    });
    time.append(days);
    clock.append(time);

    const info = document.createElement("div");
    info.className = "schedule-info";
    const volume = makeText("p", "track-sub", "");
    volume.append(makeIcon("music-note-list", "me-1"), schedule.playlist_name, " · ", makeIcon("volume-up", "mx-1"), `${schedule.volume}%`);
    const main = document.createElement("div");
    main.className = "track-main";
    main.append(makeText("p", "track-title", schedule.name), volume);
    if (schedule.is_playing) main.append(makeStatus("지금 재생 중", "is-success"));
    info.append(makeCover(schedule.playlist_name, null, "lg"), main);

    const toggleWrap = document.createElement("div");
    toggleWrap.className = "form-check form-switch mb-0 d-flex align-items-center gap-2";
    const toggle = document.createElement("input");
    toggle.className = "form-check-input m-0";
    toggle.type = "checkbox";
    toggle.setAttribute("role", "switch");
    toggle.id = `schedule-${schedule.id}-enabled`;
    toggle.checked = schedule.is_enabled;
    toggle.addEventListener("change", () => {
      toggle.disabled = true;
      updateSchedule(schedule.id, { is_enabled: toggle.checked });
    });
    const toggleLabel = makeText("label", "form-check-label small text-secondary", schedule.is_enabled ? "사용 중" : "꺼짐");
    toggleLabel.htmlFor = toggle.id;
    toggleWrap.append(toggle, toggleLabel);

    const editForm = createScheduleEditForm(schedule);
    const actions = document.createElement("div");
    actions.className = "track-actions";
    const edit = makeButton("btn btn-ghost icon-btn", "pencil", "", "수정");
    edit.addEventListener("click", () => editForm.classList.toggle("d-none"));
    const remove = makeButton("btn btn-ghost icon-btn", "trash3", "", "삭제");
    if (schedule.is_playing) {
      remove.disabled = true;
      remove.title = "재생 중인 스케줄은 삭제할 수 없어요. 먼저 끄거나 종료된 뒤 삭제해 주세요.";
    }
    const confirmDelete = makeButton("btn btn-sm btn-danger d-none", "", "정말 삭제");
    const cancelDelete = makeButton("btn btn-sm btn-ghost d-none", "", "취소");
    remove.addEventListener("click", () => {
      remove.classList.add("d-none");
      confirmDelete.classList.remove("d-none");
      cancelDelete.classList.remove("d-none");
    });
    cancelDelete.addEventListener("click", () => {
      remove.classList.remove("d-none");
      confirmDelete.classList.add("d-none");
      cancelDelete.classList.add("d-none");
    });
    confirmDelete.addEventListener("click", () => deleteSchedule(schedule));
    actions.append(edit, remove, confirmDelete, cancelDelete);

    line.append(clock, info, toggleWrap, actions);
    card.append(line, editForm);
    return card;
  }));
}

async function loadSchedules() {
  try {
    schedules = await request("/api/schedules");
    renderSchedules();
  } catch (error) {
    showError(error);
  }
}

elements.scheduleCreateForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const weekdays = [...document.querySelectorAll("[data-schedule-weekday]:checked")]
    .map((checkbox) => Number(checkbox.dataset.scheduleWeekday));
  if (!weekdays.length) {
    showNotice("스케줄을 실행할 요일을 최소 하나 이상 선택해 주세요.", "warning");
    return;
  }
  if (!elements.schedulePlaylist.value) {
    showNotice("먼저 곡이 편성된 플레이리스트를 기본 목록으로 지정해 주세요.", "warning");
    return;
  }
  try {
    await request("/api/schedules", {
      method: "POST",
      body: JSON.stringify({
        name: elements.scheduleName.value,
        weekdays,
        start_time: elements.scheduleStart.value,
        end_time: elements.scheduleEnd.value,
        timezone: "Asia/Seoul",
        playlist_id: elements.schedulePlaylist.value,
        volume: Number(elements.scheduleVolume.value),
        is_enabled: true,
      }),
    });
    elements.scheduleCreateForm.reset();
    elements.scheduleVolume.value = 30;
    await loadSchedules();
    showNotice("자동 재생 스케줄을 추가했습니다.");
  } catch (error) {
    showError(error);
  }
});

async function updateSchedule(scheduleId, changes) {
  try {
    await request(`/api/schedules/${scheduleId}`, {
      method: "PATCH",
      body: JSON.stringify(changes),
    });
    await loadSchedules();
    showNotice("스케줄 설정을 저장했습니다.");
  } catch (error) {
    showError(error);
    renderSchedules();
  }
}

async function deleteSchedule(schedule) {
  try {
    await request(`/api/schedules/${schedule.id}`, { method: "DELETE" });
    await loadSchedules();
    showNotice(`'${schedule.name}' 스케줄을 삭제했습니다.`);
  } catch (error) {
    showError(error);
  }
}

elements.scheduleRefreshButton.addEventListener("click", loadSchedules);

/* ---------- 재생 버튼 · 볼륨 ---------- */

document.querySelectorAll("[data-action]").forEach((button) => {
  button.addEventListener("click", async () => {
    try {
      button.disabled = true;
      const state = await request("/api/player/control", {
        method: "POST",
        body: JSON.stringify({ action: button.dataset.action }),
      });
      restartProgressCheck();
      render(state);
    } catch (error) {
      showError(error);
    } finally {
      const skip = ["previous", "next"].includes(button.dataset.action);
      button.disabled = skip && lastPlayerState?.queue_length === 0;
    }
  });
});

for (const button of elements.modeButtons) {
  button.addEventListener("click", async () => {
    if (!lastPlayerState || changingMode || startingQueue) return;
    const { shuffle, repeat_mode } = lastPlayerState;
    const toggleShuffle = button.dataset.mode === "shuffle";
    changingMode = true;
    renderPlaybackOptions(lastPlayerState);
    try {
      const state = await request("/api/player/options", {
        method: "PUT",
        body: JSON.stringify({
          shuffle: toggleShuffle ? !shuffle : shuffle,
          repeat_mode: toggleShuffle ? repeat_mode : nextRepeatMode[repeat_mode],
        }),
      });
      render(state);
    } catch (error) {
      showError(error);
    } finally {
      changingMode = false;
      renderPlaybackOptions(lastPlayerState);
    }
  });
}

elements.volume.addEventListener("input", renderVolumeFill);

async function saveVolume() {
  try {
    const state = await request("/api/player/volume", {
      method: "PUT",
      body: JSON.stringify({ volume: Number(elements.volume.value) }),
    });
    render(state);
  } catch (error) {
    showError(error);
  }
}

elements.volume.addEventListener("change", saveVolume);

elements.volumeNumber.addEventListener("focus", () => elements.volumeNumber.select());
elements.volumeNumber.addEventListener("change", () => {
  // 35를 355로 잘못 적었을 때 갑자기 커지지 않게, 범위를 넘으면 원래 볼륨 그대로 둠
  if (!elements.volumeNumber.validity.valid) {
    showNotice("볼륨은 0부터 100까지 숫자로 적어 주세요.", "warning");
    return;
  }
  if (elements.volumeNumber.value === "") return;
  elements.volume.value = elements.volumeNumber.value;
  renderVolumeFill();
  saveVolume();
});
elements.volumeNumber.addEventListener("blur", renderVolumeFill);
elements.volumeNumber.addEventListener("keydown", (event) => {
  if (event.key === "Escape") elements.volumeNumber.value = elements.volume.value;
  if (["Enter", "Escape"].includes(event.key)) elements.volumeNumber.blur();
});

elements.muteButton.addEventListener("click", async () => {
  try {
    const muted = elements.muteButton.getAttribute("aria-pressed") !== "true";
    const state = await request("/api/player/mute", {
      method: "PUT",
      body: JSON.stringify({ muted }),
    });
    render(state);
  } catch (error) {
    showError(error);
  }
});

elements.logoutButton.addEventListener("click", async () => {
  try {
    await request("/api/auth/logout", { method: "POST" });
    window.location.assign("/login");
  } catch (error) {
    showError(error);
  }
});

elements.reviewRefreshButton.addEventListener("click", loadReviewList);
elements.mediaRefreshButton.addEventListener("click", loadMediaLibrary);
elements.userRefreshButton.addEventListener("click", () => {
  loadPendingUsers();
  loadStudents();
});

async function refreshPlayer() {
  try {
    const previous = lastPlayerState;
    const state = await request("/api/player/status", { silent: true });
    if (previous === lastPlayerState && !startingQueue && !changingMode) {
      checkProgress(state);
      render(state);
    }
  } catch {
    // 연결 문제는 위쪽 「운영 상태」가 알려 줌
  }
}

/* ---------- 운영 상태 ---------- */

const operationsMenu = document.querySelector("#operations-menu");
const operationsSummary = document.querySelector("#operations-summary");
const operationsLabel = document.querySelector("#operations-label");
const operationsDescription = document.querySelector("#operations-description");
const operationsLogin = document.querySelector("#operations-login");
const operationsHistory = document.querySelector("#operations-history");
const emergencyStop = document.querySelector("#emergency-stop");
const emergencyRelease = document.querySelector("#emergency-release");
const historyLabels = {
  "player.play": "재생",
  "player.pause": "일시정지",
  "player.stop": "정지",
  "player.next": "다음 곡",
  "player.previous": "이전 곡",
  "player.play_all": "전체 재생",
  "player.options": "셔플 · 반복 바꾸기",
  "player.volume": "볼륨 바꾸기",
  "player.mute": "음소거 바꾸기",
  "player.emergency_stop": "비상 정지",
  "player.emergency_release": "비상 정지 해제",
  "player.emergency_failed": "비상 정지 때 재생기를 멈추지 못했어요",
  "player.sound_reconnected": "소리가 멈춰서 스피커를 다시 연결했어요",
  "player.vote_skip": "학생 스킵 투표로 다음 곡 재생",
  "player.song_deleted": "관리자가 노래를 삭제했어요",
  "player.song_reinstated": "관리자가 빠진 노래를 다시 넣었어요",
  "player.song_disliked": "아쉬워요가 많이 모여서 노래를 삭제했어요",
  "player.song_taken_out": "관리자가 이번 대기열에서 노래를 뺐어요",
  "player.song_withdrawn": "신청한 사람이 노래를 뺐어요",
  "player.nightly_cleanup": "자정 정리로 좋아요 많은 10곡만 남겼어요",
};
const scheduleLabels = {
  RUNNING: "예약 재생 시작", COMPLETED: "예약 재생 완료", FAILED: "예약 재생 실패",
};
let operations = null;
let operationsError = null;
let operationsPending = false;

const loggedOut = () => [401, 403].includes(operationsError?.status);

/* 여러 상태 가운데 지금 알아야 할 것 하나만 보여 줌. 위에 있을수록 급한 것 */
function describeOperations() {
  if (loggedOut()) {
    return ["is-danger", "로그인 풀림", "관리자 로그인이 풀렸어요. 다시 로그인해 주세요."];
  }
  if (operationsError?.status) {
    return ["is-danger", "서버 오류", "서버나 DB에 문제가 있어요. 잠시 뒤에도 그대로면 서버를 확인해 주세요."];
  }
  if (operationsError) {
    return ["is-danger", "서버 연결 끊김", "서버에 연결할 수 없어요. 인터넷과 서버가 켜져 있는지 확인해 주세요."];
  }
  if (!operations) return ["is-muted", "확인 중…", "잠시만 기다려 주세요."];
  if (operations.emergency_stopped) {
    return ["is-danger", "비상 정지 중", "해제해야 노래와 예약 재생이 다시 나와요."];
  }
  if (operations.mpd === "offline") {
    return ["is-danger", "재생기 연결 끊김", "MPD 재생기에 연결할 수 없어요. MPD가 켜져 있는지 확인해 주세요."];
  }
  if (progressStalled) {
    return ["is-warning", "소리 확인 필요", "재생 중인데 시간이 흐르지 않아요. 스피커가 꺼졌거나 연결이 끊겼는지 확인해 주세요."];
  }
  if (operations.mpd === "simulation") {
    return ["is-info", "연습 모드", "모의 재생기라서 실제 소리는 나지 않아요."];
  }
  if (operations.scheduler !== "running") {
    return ["is-warning", "자동 재생 꺼짐", "자동 스케줄과 자정 정리가 돌지 않고 있어요."];
  }
  return ["is-success", "정상", "재생기와 자동 스케줄이 잘 돌아가고 있어요."];
}

function renderOperations() {
  const [tone, label, description] = describeOperations();
  operationsSummary.className = `status-pill ${tone}`;
  // 같은 글자를 다시 넣으면 화면 읽기 프로그램이 5초마다 읽음
  if (operationsLabel.textContent !== label) operationsLabel.textContent = label;
  operationsDescription.textContent = description;
  operationsLogin.hidden = !loggedOut();
  const stopped = Boolean(operations?.emergency_stopped);
  emergencyStop.hidden = stopped;
  emergencyRelease.hidden = !stopped;
}

async function refreshOperations() {
  if (operationsPending) return;
  operationsPending = true;
  try {
    operations = await request("/api/player/operations", { silent: true });
    operationsError = null;
  } catch (error) {
    operationsError = error;
  } finally {
    operationsPending = false;
    renderOperations();
  }
}

async function refreshOperationsHistory() {
  try {
    const { controls, playback } = await request("/api/player/operations/history", { silent: true });
    const rows = [
      ...controls.map(({ action, at }) => ({ label: historyLabels[action] || action, at })),
      ...playback.map(({ result, at, error_code }) => ({
        label: [scheduleLabels[result] || result, error_code].filter(Boolean).join(" · "), at,
      })),
    ].sort((a, b) => new Date(b.at) - new Date(a.at));
    operationsHistory.replaceChildren(...rows.map(({ label, at }) => {
      const row = makeText("li", "", "");
      row.append(
        makeText("time", "", new Date(at).toLocaleString("ko-KR", {
          timeZone: "Asia/Seoul", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
        })),
        makeText("span", "", label),
      );
      return row;
    }));
    if (!rows.length) operationsHistory.append(makeText("li", "", "기록이 없습니다."));
  } catch {
    operationsHistory.replaceChildren(makeText("li", "", "이력을 조회할 수 없습니다."));
  }
}

async function changeEmergency(enabled) {
  emergencyStop.disabled = true;
  emergencyRelease.disabled = true;
  try {
    await request("/api/player/emergency", {
      method: "PUT", body: JSON.stringify({ enabled }),
    });
    showNotice(enabled ? "비상 정지가 활성화되었습니다." : "비상 정지가 해제되었습니다.");
  } catch (error) {
    showError(error);
  } finally {
    await Promise.all([refreshOperations(), refreshPlayer(), refreshOperationsHistory()]);
    emergencyStop.disabled = false;
    emergencyRelease.disabled = false;
  }
}

emergencyStop.addEventListener("click", () => changeEmergency(true));
emergencyRelease.addEventListener("click", () => {
  if (window.confirm("비상 정지를 해제하면 예약 재생이 가능해집니다. 해제할까요?")) changeEmergency(false);
});
operationsMenu.addEventListener("toggle", () => {
  if (operationsMenu.open) refreshOperationsHistory();
});
document.addEventListener("click", (event) => {
  if (!operationsMenu.contains(event.target)) operationsMenu.open = false;
});
operationsMenu.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    operationsMenu.open = false;
    operationsSummary.focus();
  }
});

elements.reviewFilters.addEventListener("click", (event) => {
  const button = event.target.closest("[data-review-filter]");
  if (!button) return;
  activeReviewFilter = button.dataset.reviewFilter;
  renderReviewList();
});

/* ---------- 왼쪽 메뉴 ---------- */

const tabButtons = [...document.querySelectorAll("#admin-menu [data-tab]")];
const tabPanels = [...document.querySelectorAll("[data-tab-panel]")];
const tabGlows = {
  playback: "rgba(139, 124, 255, 0.3)",
  playlists: "rgba(255, 111, 174, 0.22)",
  schedules: "rgba(76, 230, 226, 0.2)",
  requests: "rgba(251, 191, 36, 0.18)",
  media: "rgba(52, 211, 153, 0.18)",
  users: "rgba(96, 165, 250, 0.2)",
};
const hashToTab = {
  playback: "playback",
  "playback-control": "playback",
  users: "users",
  "user-approval-heading": "users",
  requests: "requests",
  "review-heading": "requests",
  media: "media",
  "media-library-heading": "media",
  playlists: "playlists",
  "playlist-heading": "playlists",
  schedules: "schedules",
  "schedule-heading": "schedules",
};

function activateTab(tabName, { updateHash = true } = {}) {
  const validTab = tabButtons.some((button) => button.dataset.tab === tabName)
    ? tabName
    : "playback";

  tabButtons.forEach((button) => {
    const active = button.dataset.tab === validTab;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-selected", String(active));
    button.tabIndex = active ? 0 : -1;
  });

  tabPanels.forEach((panel) => {
    const active = panel.dataset.tabPanel === validTab;
    panel.classList.toggle("d-none", !active);
    panel.hidden = !active;
  });

  elements.appMain.style.setProperty("--page-glow", tabGlows[validTab]);
  if (validTab === "users") loadStudents();

  if (validTab === "playback" && lastPlayerState && queueSnapshot) {
    queueDisplayKey = "";
    renderQueue(lastPlayerState);
  }

  if (updateHash && window.location.hash !== `#${validTab}`) {
    window.history.replaceState(null, "", `#${validTab}`);
    window.scrollTo({ top: 0 });
  }
}

tabButtons.forEach((button, index) => {
  button.addEventListener("click", () => activateTab(button.dataset.tab));
  button.addEventListener("keydown", (event) => {
    const forward = event.key === "ArrowRight" || event.key === "ArrowDown";
    const backward = event.key === "ArrowLeft" || event.key === "ArrowUp";
    if (!forward && !backward) return;
    event.preventDefault();
    const offset = forward ? 1 : -1;
    const nextButton = tabButtons[(index + offset + tabButtons.length) % tabButtons.length];
    nextButton.focus();
    activateTab(nextButton.dataset.tab);
  });
});

window.addEventListener("hashchange", () => {
  const key = window.location.hash.replace(/^#/, "");
  activateTab(hashToTab[key] || "playback", { updateHash: false });
});

const initialHash = window.location.hash.replace(/^#/, "");
activateTab(hashToTab[initialHash] || "playback", { updateHash: false });

/* ---------- 시작 ---------- */

refreshOperations();
window.setInterval(refreshOperations, 5000);
refreshPlayer();
window.setInterval(refreshPlayer, 5000);
window.setInterval(() => {
  if (
    lastPlayerState?.playback_state === "playing" &&
    !progressStalled &&
    lastPlayerState.current_track?.duration_seconds > 0 &&
    lastPlayerState.progress_seconds < lastPlayerState.current_track.duration_seconds
  ) {
    lastPlayerState.progress_seconds += 1;
    renderProgress(
      lastPlayerState.progress_seconds,
      lastPlayerState.current_track.duration_seconds,
    );
  }
}, 1000);
loadReviewList();
loadMediaLibrary();
loadPendingUsers();
loadPlaylistBuilder();
loadAutoPlaylist();
loadSchedules();
