const stateLabels = {
  stopped: ["정지", "text-bg-secondary"],
  playing: ["재생 중", "text-bg-success"],
  paused: ["일시정지", "text-bg-warning"],
};

const csrfToken = document.querySelector('meta[name="csrf-token"]').content;

const elements = {
  alert: document.querySelector("#alert"),
  stateBadge: document.querySelector("#state-badge"),
  trackTitle: document.querySelector("#track-title"),
  trackArtist: document.querySelector("#track-artist"),
  trackProgress: document.querySelector("#track-progress"),
  elapsedTime: document.querySelector("#elapsed-time"),
  durationTime: document.querySelector("#duration-time"),
  nextTitle: document.querySelector("#next-title"),
  nextArtist: document.querySelector("#next-artist"),
  volume: document.querySelector("#volume"),
  volumeValue: document.querySelector("#volume-value"),
  muteButton: document.querySelector("#mute-button"),
  logoutButton: document.querySelector("#logout-button"),
  pendingUserList: document.querySelector("#pending-user-list"),
  userRefreshButton: document.querySelector("#user-refresh-button"),
  reviewList: document.querySelector("#review-list"),
  reviewRefreshButton: document.querySelector("#review-refresh-button"),
  mediaLibraryList: document.querySelector("#media-library-list"),
  mediaRefreshButton: document.querySelector("#media-refresh-button"),
  playlistCreateForm: document.querySelector("#playlist-create-form"),
  playlistName: document.querySelector("#playlist-name"),
  playlistDescription: document.querySelector("#playlist-description"),
  playlistSelect: document.querySelector("#playlist-select"),
  readyTrackSelect: document.querySelector("#ready-track-select"),
  playlistQueue: document.querySelector("#playlist-queue"),
  playlistAddTrack: document.querySelector("#playlist-add-track"),
  playlistSaveButton: document.querySelector("#playlist-save-button"),
  playlistActivateButton: document.querySelector("#playlist-activate-button"),
  playlistDuration: document.querySelector("#playlist-duration"),
  playlistEditButton: document.querySelector("#playlist-edit-button"),
  playlistDeleteButton: document.querySelector("#playlist-delete-button"),
  playlistRefreshButton: document.querySelector("#playlist-refresh-button"),
  scheduleCreateForm: document.querySelector("#schedule-create-form"),
  scheduleName: document.querySelector("#schedule-name"),
  schedulePlaylist: document.querySelector("#schedule-playlist"),
  scheduleStart: document.querySelector("#schedule-start"),
  scheduleEnd: document.querySelector("#schedule-end"),
  scheduleVolume: document.querySelector("#schedule-volume"),
  scheduleList: document.querySelector("#schedule-list"),
  scheduleRefreshButton: document.querySelector("#schedule-refresh-button"),
  playerRefreshButton: document.querySelector("#player-refresh-button"),
};

let readyTracks = [];
let playlists = [];
let editingTrackIds = [];
let schedules = [];

function formatTime(seconds) {
  const minutes = Math.floor(seconds / 60);
  return `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
}

function render(state) {
  const [label, badgeClass] = stateLabels[state.playback_state];
  elements.stateBadge.className = `badge ${badgeClass}`;
  elements.stateBadge.textContent = label;
  elements.trackTitle.textContent = state.current_track.title;
  elements.trackArtist.textContent = state.current_track.artist;
  elements.nextTitle.textContent = state.next_track.title;
  elements.nextArtist.textContent = state.next_track.artist;
  elements.elapsedTime.textContent = formatTime(state.progress_seconds);
  elements.durationTime.textContent = formatTime(state.current_track.duration_seconds);

  const progress = state.current_track.duration_seconds
    ? (state.progress_seconds / state.current_track.duration_seconds) * 100
    : 0;
  elements.trackProgress.style.width = `${progress}%`;

  elements.volume.value = state.volume;
  elements.volumeValue.textContent = `${state.volume}%`;
  elements.muteButton.textContent = state.muted ? "음소거 해제" : "음소거";
  elements.muteButton.setAttribute("aria-pressed", String(state.muted));
  elements.muteButton.classList.toggle("btn-info", state.muted);
  elements.muteButton.classList.toggle("btn-outline-info", !state.muted);
}

function showError(error) {
  elements.alert.textContent = `요청 처리에 실패했습니다: ${error.message}`;
  elements.alert.classList.remove("d-none");
}

async function request(url, options = {}) {
  elements.alert.classList.add("d-none");
  const isFormData = options.body instanceof FormData;
  const response = await fetch(url, {
    ...options,
    headers: {
      ...(!isFormData ? { "Content-Type": "application/json" } : {}),
      ...(options.method && options.method !== "GET" ? { "X-CSRF-Token": csrfToken } : {}),
      ...options.headers,
    },
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.detail || `HTTP ${response.status}`);
  }
  if (response.status === 204) return null;
  return response.json();
}

const reviewStatusLabels = {
  PENDING: "승인 대기",
  APPROVED: "승인",
  REJECTED: "반려",
};

function makeText(tagName, className, text) {
  const element = document.createElement(tagName);
  element.className = className;
  element.textContent = text;
  return element;
}

function renderPendingUsers(users) {
  if (!users.length) {
    elements.pendingUserList.innerHTML = '<p class="text-secondary mb-0">승인 대기 중인 학생이 없습니다.</p>';
    return;
  }
  elements.pendingUserList.replaceChildren(...users.map((user) => {
    const article = document.createElement("article");
    article.className = "request-item border rounded-3 p-3 d-flex flex-wrap justify-content-between align-items-center gap-3";
    const details = document.createElement("div");
    details.append(
      makeText("h3", "h6 fw-bold mb-1", user.name),
      makeText("p", "small text-secondary mb-0", user.email),
    );
    const approve = makeText("button", "btn btn-sm btn-success", "가입 승인");
    approve.type = "button";
    approve.addEventListener("click", async () => {
      approve.disabled = true;
      try {
        await request(`/api/users/${user.id}/approve`, { method: "POST" });
        await loadPendingUsers();
      } catch (error) {
        showError(error);
        approve.disabled = false;
      }
    });
    article.append(details, approve);
    return article;
  }));
}

async function loadPendingUsers() {
  try {
    renderPendingUsers(await request("/api/users/pending"));
  } catch (error) {
    showError(error);
  }
}

function renderReviewList(items) {
  if (!items.length) {
    elements.reviewList.innerHTML = '<p class="text-secondary mb-0">접수된 신청곡이 없습니다.</p>';
    return;
  }

  elements.reviewList.replaceChildren(...items.map((item) => {
    const article = document.createElement("article");
    article.className = "request-item border rounded-3 p-3";

    const header = document.createElement("div");
    header.className = "d-flex flex-wrap justify-content-between align-items-start gap-3";
    const details = document.createElement("div");
    details.append(
      makeText("h3", "h6 fw-bold mb-1", item.title),
      makeText("p", "small text-secondary mb-1", item.artist_or_channel || "가수·채널 미입력"),
      makeText(
        "p",
        "small mb-2",
        item.request_count > 1
          ? `신청자 ${item.request_count}명: ${item.requesters.map((requester) => requester.name).join(", ")}`
          : `신청자: ${item.requester_name} (${item.requester_email})`,
      ),
    );
    const link = document.createElement("a");
    link.href = item.youtube_url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.className = "small";
    link.textContent = "YouTube에서 검토";
    details.append(link);
    const badge = makeText("span", `badge flex-shrink-0 request-status-${item.status.toLowerCase()}`, reviewStatusLabels[item.status] || item.status);
    header.append(details, badge);
    article.append(header);

    if (item.comment) article.append(makeText("p", "small mt-3 mb-0", `학생 메모: ${item.comment}`));
    if (item.reject_reason) article.append(makeText("p", "small text-danger mt-2 mb-0", `반려 사유: ${item.reject_reason}`));

    if (item.status === "PENDING") {
      const controls = document.createElement("div");
      controls.className = "d-flex flex-wrap gap-2 mt-3";
      const approve = makeText("button", "btn btn-sm btn-success", "승인");
      approve.type = "button";
      approve.addEventListener("click", () => reviewRequest(item.id, "APPROVE"));
      const reject = makeText("button", "btn btn-sm btn-outline-danger", "반려");
      reject.type = "button";
      reject.addEventListener("click", () => {
        const reason = window.prompt("반려 사유를 입력해 주세요.");
        if (reason !== null) reviewRequest(item.id, "REJECT", reason);
      });
      controls.append(approve, reject);
      article.append(controls);
    }

    if (item.status === "APPROVED" && item.media_status !== "READY") {
      article.append(createMediaUploadForm(item));
    } else if (item.media_status === "READY") {
      article.append(makeText("p", "small text-success mt-3 mb-0", `재생 준비 완료 · ${item.media_original_filename || "등록된 음원"}`));
    }
    return article;
  }));
}

function createMediaUploadForm(item) {
  const form = document.createElement("form");
  form.className = "media-upload-form border-top mt-3 pt-3";

  const title = makeText("p", "small fw-bold mb-2", "권한이 확인된 로컬 음원 등록");
  const file = document.createElement("input");
  file.type = "file";
  file.accept = ".mp3,.ogg,.flac,audio/mpeg,audio/ogg,audio/flac";
  file.className = "form-control form-control-sm mb-2";
  file.required = true;

  const note = document.createElement("input");
  note.type = "text";
  note.className = "form-control form-control-sm mb-2";
  note.placeholder = "권리 근거 (예: 직접 제작, 사용 허가 문서 확인)";
  note.maxLength = 500;
  note.required = true;

  const checkWrapper = document.createElement("label");
  checkWrapper.className = "form-check small mb-2";
  const check = document.createElement("input");
  check.type = "checkbox";
  check.className = "form-check-input";
  check.required = true;
  const checkText = document.createElement("span");
  checkText.className = "form-check-label ms-1";
  checkText.textContent = "이 파일의 저장·재생 권한을 확인했습니다.";
  checkWrapper.append(check, checkText);

  const submit = makeText("button", "btn btn-sm btn-primary", "음원 등록");
  submit.type = "submit";
  form.append(title, file, note, checkWrapper, submit);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submit.disabled = true;
    const body = new FormData();
    body.append("track_id", item.track_id);
    body.append("rights_confirmed", String(check.checked));
    body.append("rights_note", note.value);
    body.append("file", file.files[0]);
    try {
      await request("/api/media/upload", { method: "POST", body });
      await Promise.all([loadReviewList(), loadMediaLibrary(), loadPlaylistBuilder()]);
    } catch (error) {
      showError(error);
    } finally {
      submit.disabled = false;
    }
  });
  return form;
}

async function loadReviewList() {
  try {
    renderReviewList(await request("/api/requests"));
  } catch (error) {
    showError(error);
  }
}

function formatBytes(bytes) {
  if (bytes === null || bytes === undefined) return "파일 미등록";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

async function loadMediaLibrary() {
  try {
    const items = await request("/api/media");
    if (!items.length) {
      elements.mediaLibraryList.replaceChildren(makeText("p", "text-secondary mb-0", "아직 관리 중인 음원이 없습니다."));
      return;
    }
    elements.mediaLibraryList.replaceChildren(...items.map((item) => {
      const article = document.createElement("article");
      article.className = "request-item border rounded-3 p-3";
      const header = document.createElement("div");
      header.className = "d-flex flex-wrap justify-content-between align-items-start gap-2";
      const details = document.createElement("div");
      details.append(
        makeText("h3", "h6 fw-bold mb-1", item.title),
        makeText("p", "small text-secondary mb-1", item.artist_or_channel || "가수·채널 미입력"),
        makeText("p", "small mb-0", item.original_filename
          ? `${item.original_filename} · ${formatBytes(item.size_bytes)} · ${formatTime(item.duration_seconds || 0)}`
          : "승인 완료 · 음원 파일 등록 대기"),
      );
      const badge = makeText("span", `badge request-status-${item.status === "READY" ? "approved" : "pending"}`, item.status);
      header.append(details, badge);
      article.append(header);
      if (item.rights_note) article.append(makeText("p", "small text-secondary mt-2 mb-0", `권리 확인: ${item.rights_note}`));
      return article;
    }));
  } catch (error) {
    showError(error);
  }
}

async function reviewRequest(requestId, decision, rejectReason = null) {
  try {
    await request(`/api/requests/${requestId}/review`, {
      method: "POST",
      body: JSON.stringify({ decision, reject_reason: rejectReason }),
    });
    await loadReviewList();
    await loadMediaLibrary();
  } catch (error) {
    showError(error);
  }
}

function currentPlaylist() {
  return playlists.find((playlist) => playlist.id === elements.playlistSelect.value);
}

function renderPlaylistSelectors(selectedPlaylistId = null) {
  elements.playlistSelect.replaceChildren(...playlists.map((playlist) => {
    const option = document.createElement("option");
    option.value = playlist.id;
    option.textContent = `${playlist.is_active ? "● " : ""}${playlist.name}`;
    return option;
  }));
  elements.readyTrackSelect.replaceChildren(...readyTracks.map((track) => {
    const option = document.createElement("option");
    option.value = track.id;
    option.textContent = `${track.title} · ${track.artist_or_channel || "가수 미입력"}`;
    return option;
  }));

  if (selectedPlaylistId && playlists.some((item) => item.id === selectedPlaylistId)) {
    elements.playlistSelect.value = selectedPlaylistId;
  }
  const playlist = currentPlaylist();
  editingTrackIds = playlist ? playlist.items.map((item) => item.id) : [];
  renderPlaylistQueue();
  const disabled = !playlist;
  elements.playlistSaveButton.disabled = disabled;
  elements.playlistActivateButton.disabled = disabled;
  elements.playlistEditButton.disabled = disabled;
  elements.playlistDeleteButton.disabled = disabled;
  elements.playlistAddTrack.disabled = disabled || !readyTracks.length;
  renderSchedulePlaylistOptions();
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

function renderPlaylistQueue() {
  const tracksById = new Map([...(currentPlaylist()?.items || []), ...readyTracks].map((track) => [track.id, track]));
  const seconds = editingTrackIds.reduce((total, id) => total + (tracksById.get(id)?.duration_seconds || 0), 0);
  elements.playlistDuration.textContent = `총 ${formatTime(seconds)}`;
  if (!editingTrackIds.length) {
    elements.playlistQueue.innerHTML = '<p class="small text-secondary mb-0">아직 편성된 곡이 없습니다.</p>';
    return;
  }
  elements.playlistQueue.replaceChildren(...editingTrackIds.map((trackId, index) => {
    const track = tracksById.get(trackId);
    const row = document.createElement("div");
    row.className = "playlist-queue-item";
    const label = makeText("span", "small", `${index + 1}. ${track?.title || "알 수 없는 곡"}`);
    const controls = document.createElement("div");
    controls.className = "btn-group btn-group-sm";
    const up = makeText("button", "btn btn-outline-light", "↑");
    up.type = "button";
    up.disabled = index === 0;
    up.addEventListener("click", () => movePlaylistTrack(index, -1));
    const down = makeText("button", "btn btn-outline-light", "↓");
    down.type = "button";
    down.disabled = index === editingTrackIds.length - 1;
    down.addEventListener("click", () => movePlaylistTrack(index, 1));
    const remove = makeText("button", "btn btn-outline-danger", "삭제");
    remove.type = "button";
    remove.addEventListener("click", () => {
      editingTrackIds.splice(index, 1);
      renderPlaylistQueue();
    });
    controls.append(up, down, remove);
    row.append(label, controls);
    return row;
  }));
}

function movePlaylistTrack(index, offset) {
  const target = index + offset;
  [editingTrackIds[index], editingTrackIds[target]] = [editingTrackIds[target], editingTrackIds[index]];
  renderPlaylistQueue();
}

async function loadPlaylistBuilder(selectedPlaylistId = null) {
  try {
    [readyTracks, playlists] = await Promise.all([
      request("/api/tracks"),
      request("/api/playlists"),
    ]);
    renderPlaylistSelectors(selectedPlaylistId);
  } catch (error) {
    showError(error);
  }
}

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
    await loadPlaylistBuilder(created.id);
  } catch (error) {
    showError(error);
  }
});

elements.playlistSelect.addEventListener("change", () => {
  const playlist = currentPlaylist();
  editingTrackIds = playlist ? playlist.items.map((item) => item.id) : [];
  renderPlaylistQueue();
});

elements.playlistAddTrack.addEventListener("click", () => {
  const trackId = elements.readyTrackSelect.value;
  if (!trackId || editingTrackIds.includes(trackId)) return;
  editingTrackIds.push(trackId);
  renderPlaylistQueue();
});

elements.playlistSaveButton.addEventListener("click", async () => {
  const playlist = currentPlaylist();
  if (!playlist) return;
  try {
    await request(`/api/playlists/${playlist.id}/items`, {
      method: "PUT",
      body: JSON.stringify({ track_ids: editingTrackIds }),
    });
    await loadPlaylistBuilder(playlist.id);
  } catch (error) {
    showError(error);
  }
});

elements.playlistActivateButton.addEventListener("click", async () => {
  const playlist = currentPlaylist();
  if (!playlist) return;
  try {
    await request(`/api/playlists/${playlist.id}/activate`, { method: "POST" });
    await loadPlaylistBuilder(playlist.id);
  } catch (error) {
    showError(error);
  }
});

elements.playlistRefreshButton.addEventListener("click", () => loadPlaylistBuilder(elements.playlistSelect.value));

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
    await loadPlaylistBuilder();
  } catch (error) {
    showError(error);
  }
});

const weekdayLabels = ["월", "화", "수", "목", "금", "토", "일"];

function renderSchedules() {
  if (!schedules.length) {
    elements.scheduleList.innerHTML = '<p class="small text-secondary mb-0">등록된 스케줄이 없습니다.</p>';
    return;
  }
  elements.scheduleList.replaceChildren(...schedules.map((schedule) => {
    const article = document.createElement("article");
    article.className = "request-item border rounded-3 p-3";
    const header = document.createElement("div");
    header.className = "d-flex flex-wrap justify-content-between gap-3";
    const details = document.createElement("div");
    details.append(
      makeText("h3", "h6 fw-bold mb-1", schedule.name),
      makeText("p", "small mb-1", `${schedule.weekdays.map((day) => weekdayLabels[day]).join("·")} ${schedule.start_time.slice(0, 5)}–${schedule.end_time.slice(0, 5)}`),
      makeText("p", "small text-secondary mb-0", `${schedule.playlist_name} · 볼륨 ${schedule.volume}% · Asia/Seoul`),
    );
    const badge = makeText("span", `badge ${schedule.is_enabled ? "text-bg-success" : "text-bg-secondary"}`, schedule.is_enabled ? "사용 중" : "중지됨");
    header.append(details, badge);
    article.append(header);

    const controls = document.createElement("div");
    controls.className = "d-flex flex-wrap gap-2 mt-3";
    const toggle = makeText("button", "btn btn-sm btn-outline-info", schedule.is_enabled ? "사용 중지" : "다시 사용");
    toggle.type = "button";
    toggle.addEventListener("click", () => updateSchedule(schedule.id, { is_enabled: !schedule.is_enabled }));
    const edit = makeText("button", "btn btn-sm btn-outline-light", "시간·볼륨 수정");
    edit.type = "button";
    edit.addEventListener("click", () => editSchedule(schedule));
    const remove = makeText("button", "btn btn-sm btn-outline-danger", "삭제");
    remove.type = "button";
    remove.addEventListener("click", () => deleteSchedule(schedule));
    controls.append(toggle, edit, remove);
    article.append(controls);
    return article;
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
  } catch (error) {
    showError(error);
  }
}

function editSchedule(schedule) {
  const startTime = window.prompt("시작 시간 (HH:MM)", schedule.start_time.slice(0, 5));
  if (startTime === null) return;
  const endTime = window.prompt("종료 시간 (HH:MM)", schedule.end_time.slice(0, 5));
  if (endTime === null) return;
  const volume = window.prompt("볼륨 (0–100)", String(schedule.volume));
  if (volume === null) return;
  updateSchedule(schedule.id, { start_time: startTime, end_time: endTime, volume: Number(volume) });
}

async function deleteSchedule(schedule) {
  if (!window.confirm(`'${schedule.name}' 스케줄을 삭제할까요?`)) return;
  try {
    await request(`/api/schedules/${schedule.id}`, { method: "DELETE" });
    await loadSchedules();
  } catch (error) {
    showError(error);
  }
}

elements.scheduleRefreshButton.addEventListener("click", loadSchedules);

document.querySelectorAll("[data-action]").forEach((button) => {
  button.addEventListener("click", async () => {
    try {
      button.disabled = true;
      const state = await request("/api/player/control", {
        method: "POST",
        body: JSON.stringify({ action: button.dataset.action }),
      });
      render(state);
    } catch (error) {
      showError(error);
    } finally {
      button.disabled = false;
    }
  });
});

elements.volume.addEventListener("input", () => {
  elements.volumeValue.textContent = `${elements.volume.value}%`;
});

elements.volume.addEventListener("change", async () => {
  try {
    const state = await request("/api/player/volume", {
      method: "PUT",
      body: JSON.stringify({ volume: Number(elements.volume.value) }),
    });
    render(state);
  } catch (error) {
    showError(error);
  }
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
elements.userRefreshButton.addEventListener("click", loadPendingUsers);

async function refreshPlayer() {
  elements.playerRefreshButton.disabled = true;
  elements.playerRefreshButton.textContent = "확인 중…";
  try {
    render(await request("/api/player/status"));
  } catch (error) {
    showError(error);
  } finally {
    elements.playerRefreshButton.disabled = false;
    elements.playerRefreshButton.textContent = "상태 새로고침";
  }
}

elements.playerRefreshButton.addEventListener("click", refreshPlayer);
const operationsStatus = document.querySelector("#operations-status");
const operationsHistory = document.querySelector("#operations-history");
const emergencyStop = document.querySelector("#emergency-stop");
const emergencyRelease = document.querySelector("#emergency-release");
const serviceLabels = {
  online: "정상", offline: "연결 실패", simulation: "모의 재생",
  running: "실행 중", inactive: "꺼짐", unverified: "미확인",
};
let operationsPending = false;

async function refreshOperations() {
  if (operationsPending) return;
  operationsPending = true;
  try {
    const state = await request("/api/player/operations");
    operationsStatus.textContent = [
      ["웹", state.web], ["DB", state.database], ["MPD", state.mpd],
      ["오디오", state.audio], ["스케줄러", state.scheduler],
    ].map(([name, value]) => `${name} ${serviceLabels[value]}`).join(" · ")
      + (state.emergency_stopped ? " · 비상 정지 중" : "");
    emergencyRelease.disabled = !state.emergency_stopped;
  } catch {
    operationsStatus.textContent = "운영 상태를 조회할 수 없습니다. 웹 또는 DB 연결을 확인해 주세요.";
  } finally {
    operationsPending = false;
  }
}

async function refreshOperationsHistory() {
  try {
    const { controls, playback } = await request("/api/player/operations/history");
    const rows = [
      ...controls.map(({ action, at }) => ({ label: action, at })),
      ...playback.map(({ result, at, error_code }) => ({
        label: error_code ? `${result} · ${error_code}` : result, at,
      })),
    ].sort((a, b) => new Date(b.at) - new Date(a.at));
    operationsHistory.replaceChildren(...rows.map(({ label, at }) =>
      makeText("li", "", `${new Date(at).toLocaleString("ko-KR", { timeZone: "Asia/Seoul" })} · ${label}`)
    ));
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
  } catch (error) {
    showError(error);
  } finally {
    emergencyStop.disabled = false;
    await Promise.all([refreshOperations(), refreshPlayer(), refreshOperationsHistory()]);
  }
}

emergencyStop.addEventListener("click", () => changeEmergency(true));
emergencyRelease.addEventListener("click", () => {
  if (window.confirm("비상 정지를 해제하면 예약 재생이 가능해집니다. 해제할까요?")) changeEmergency(false);
});
operationsHistory.parentElement.addEventListener("toggle", () => {
  if (operationsHistory.parentElement.open) refreshOperationsHistory();
});
refreshOperations();
window.setInterval(refreshOperations, 5000);
refreshPlayer();
window.setInterval(refreshPlayer, 5000);
loadReviewList();
loadMediaLibrary();
loadPendingUsers();
loadPlaylistBuilder();
loadSchedules();
