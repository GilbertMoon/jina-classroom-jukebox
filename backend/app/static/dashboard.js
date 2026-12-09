const stateLabels = {
  stopped: ["정지", "text-bg-secondary"],
  playing: ["재생 중", "text-bg-success"],
  paused: ["일시정지", "text-bg-warning"],
};

const csrfToken = document.querySelector('meta[name="csrf-token"]').content;

const elements = {
  alert: document.querySelector("#alert"),
  connectionBadge: document.querySelector("#connection-badge"),
  connectionTitle: document.querySelector("#connection-title"),
  connectionDescription: document.querySelector("#connection-description"),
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
  reviewFilters: document.querySelector("#review-filters"),
  reviewList: document.querySelector("#review-list"),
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
  playlistCreateForm: document.querySelector("#playlist-create-form"),
  playlistName: document.querySelector("#playlist-name"),
  playlistDescription: document.querySelector("#playlist-description"),
  playlistSelect: document.querySelector("#playlist-select"),
  readyTrackSelect: document.querySelector("#ready-track-select"),
  playlistQueue: document.querySelector("#playlist-queue"),
  playlistAddTrack: document.querySelector("#playlist-add-track"),
  playlistSaveButton: document.querySelector("#playlist-save-button"),
  playlistActivateButton: document.querySelector("#playlist-activate-button"),
  playlistPlayButton: document.querySelector("#playlist-play-button"),
  playlistDirtyBadge: document.querySelector("#playlist-dirty-badge"),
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

let reviewItems = [];
let activeReviewFilter = "all";
let readyTracks = [];
let playlists = [];
let editingTrackIds = [];
let schedules = [];
let lastPlayerState = null;

function formatTime(seconds) {
  const minutes = Math.floor(seconds / 60);
  return `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
}

function renderConnection(backend, connected) {
  if (backend === "mpd" && connected) {
    elements.connectionBadge.className = "badge text-bg-success";
    elements.connectionBadge.textContent = "MPD Online";
    elements.connectionTitle.textContent = "MPD 오디오 서버 연결됨";
    elements.connectionDescription.textContent =
      "실제 MPD 오디오 장치와 연결되어 있습니다. 재생·볼륨 명령이 즉시 출력됩니다.";
    return;
  }
  if (!connected) {
    elements.connectionBadge.className = "badge text-bg-danger";
    elements.connectionBadge.textContent = backend === "mpd" ? "MPD Offline" : "연결 끊김";
    elements.connectionTitle.textContent = "오디오 재생 서버 오프라인";
    elements.connectionDescription.textContent =
      "MPD 서버에 연결할 수 없습니다. MPD 실행 상태와 포트(6600)를 확인해 주세요.";
    return;
  }
  elements.connectionBadge.className = "badge text-bg-info";
  elements.connectionBadge.textContent = "모의 재생기";
  elements.connectionTitle.textContent = "개발용 모의 플레이어 모드";
  elements.connectionDescription.textContent =
    "현재 메모리 모의 재생기로 동작 중입니다. 실제 소리를 내려면 PLAYER_BACKEND=mpd로 전환하세요.";
}

function renderProgress(elapsedSeconds, durationSeconds) {
  elements.elapsedTime.textContent = formatTime(elapsedSeconds);
  elements.durationTime.textContent = formatTime(durationSeconds);
  const progress = durationSeconds
    ? Math.min(100, (elapsedSeconds / durationSeconds) * 100)
    : 0;
  elements.trackProgress.style.width = `${progress}%`;
}

function render(state) {
  lastPlayerState = {
    ...state,
    current_track: { ...state.current_track },
  };
  renderConnection(state.backend || state.connection || "fake", state.connected !== false);
  const [label, badgeClass] = stateLabels[state.playback_state] || stateLabels.stopped;
  elements.stateBadge.className = `badge ${badgeClass}`;
  elements.stateBadge.textContent = label;
  elements.trackTitle.textContent = state.current_track.title;
  elements.trackArtist.textContent = state.current_track.artist;
  elements.nextTitle.textContent = state.next_track.title;
  elements.nextArtist.textContent = state.next_track.artist;
  renderProgress(state.progress_seconds, state.current_track.duration_seconds);

  elements.volume.value = state.volume;
  elements.volumeValue.textContent = `${state.volume}%`;
  elements.muteButton.textContent = state.muted ? "음소거 해제" : "음소거";
  elements.muteButton.setAttribute("aria-pressed", String(state.muted));
  elements.muteButton.classList.toggle("btn-info", state.muted);
  elements.muteButton.classList.toggle("btn-outline-info", !state.muted);
}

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
    throw new Error(extractErrorMessage(payload, response.status));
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

function updateTabBadge(tabName, count) {
  const badge = document.querySelector(`[data-tab-badge="${tabName}"]`);
  if (!badge) return;
  badge.textContent = String(count);
  badge.classList.toggle("d-none", count <= 0);
}

function renderPendingUsers(users) {
  updateTabBadge("users", users.length);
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

function matchesReviewFilter(item, filter) {
  if (filter === "pending") return item.status === "PENDING";
  if (filter === "needs_media") return item.status === "APPROVED" && item.media_status !== "READY";
  if (filter === "done") return item.status === "REJECTED" || item.media_status === "READY";
  return true;
}

function updateReviewFilterCounts() {
  const labels = {
    all: "전체",
    pending: "승인 대기",
    needs_media: "음원 등록 대기",
    done: "완료·반려",
  };
  const actionNeededCount = reviewItems.filter(
    (item) => matchesReviewFilter(item, "pending") || matchesReviewFilter(item, "needs_media"),
  ).length;
  updateTabBadge("requests", actionNeededCount);
  elements.reviewFilters.querySelectorAll("[data-review-filter]").forEach((button) => {
    const key = button.dataset.reviewFilter;
    const count = reviewItems.filter((item) => matchesReviewFilter(item, key)).length;
    button.textContent = `${labels[key]} (${count})`;
    button.classList.toggle("is-active", key === activeReviewFilter);
  });
}

function renderReviewList(items = reviewItems) {
  reviewItems = items;
  updateReviewFilterCounts();
  const filtered = reviewItems.filter((item) => matchesReviewFilter(item, activeReviewFilter));
  if (!filtered.length) {
    const emptyText = reviewItems.length
      ? "선택한 조건에 해당하는 신청곡이 없습니다."
      : "접수된 신청곡이 없습니다.";
    elements.reviewList.innerHTML = `<p class="text-secondary mb-0">${emptyText}</p>`;
    return;
  }

  elements.reviewList.replaceChildren(...filtered.map((item) => {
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

      const rejectForm = document.createElement("form");
      rejectForm.className = "inline-action-form d-none mt-3";
      const rejectInput = document.createElement("input");
      rejectInput.type = "text";
      rejectInput.className = "form-control form-control-sm";
      rejectInput.placeholder = "반려 사유를 입력해 주세요 (학생에게 표시됩니다)";
      rejectInput.maxLength = 500;
      rejectInput.required = true;
      const rejectSubmit = makeText("button", "btn btn-sm btn-danger flex-shrink-0", "반려 확정");
      rejectSubmit.type = "submit";
      const rejectCancel = makeText("button", "btn btn-sm btn-outline-secondary flex-shrink-0", "취소");
      rejectCancel.type = "button";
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

      const reject = makeText("button", "btn btn-sm btn-outline-danger", "반려");
      reject.type = "button";
      reject.addEventListener("click", () => {
        rejectForm.classList.toggle("d-none");
        if (!rejectForm.classList.contains("d-none")) {
          rejectInput.focus();
        }
      });
      controls.append(approve, reject);
      article.append(controls, rejectForm);
    }

    if (item.status === "APPROVED" && item.media_status === "PROCESSING") {
      article.append(makeText("p", "small text-info mt-3 mb-0", "⬇ yt-dlp 다운로드 및 Loudness 정규화 처리 중…"));
    } else if (item.status === "APPROVED" && item.media_status !== "READY") {
      if (item.youtube_url) {
        article.append(createYtDlpDownloadForm(item));
      }
      article.append(createMediaUploadForm(item));
    } else if (item.media_status === "READY") {
      article.append(makeText("p", "small text-success mt-3 mb-0", `재생 준비 완료 · ${item.media_original_filename || "등록된 음원"}`));
    }
    return article;
  }));
}

function createYtDlpDownloadForm(item) {
  const form = document.createElement("form");
  form.className = "media-upload-form border-top mt-3 pt-3";

  const title = makeText("p", "small fw-bold text-info mb-2", "⬇ yt-dlp로 YouTube 음원 자동 다운로드");
  const row = document.createElement("div");
  row.className = "d-flex flex-wrap align-items-center justify-content-between gap-2";

  const loudnormWrapper = document.createElement("label");
  loudnormWrapper.className = "form-check small mb-0";
  const loudnorm = document.createElement("input");
  loudnorm.type = "checkbox";
  loudnorm.className = "form-check-input";
  loudnorm.checked = true;
  const loudnormText = document.createElement("span");
  loudnormText.className = "form-check-label ms-1";
  loudnormText.textContent = "Loudness 정규화 (-16 LUFS)";
  loudnormWrapper.append(loudnorm, loudnormText);

  const submit = makeText("button", "btn btn-sm btn-info", "⬇ yt-dlp로 음원 받기");
  submit.type = "submit";
  row.append(loudnormWrapper, submit);
  form.append(title, row);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submit.disabled = true;
    submit.textContent = "다운로드·정규화 중…";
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
        loadPlaylistBuilder(elements.playlistSelect.value),
      ]);
      const normLabel = result?.loudnorm_applied ? " (Loudness 정규화 완료)" : "";
      showNotice(`'${item.title}' 음원을 yt-dlp로 내려받았습니다${normLabel}.`);
    } catch (error) {
      showError(error);
    } finally {
      submit.disabled = false;
      submit.textContent = "⬇ yt-dlp로 음원 받기";
    }
  });
  return form;
}

function createMediaUploadForm(item) {
  const form = document.createElement("form");
  form.className = "media-upload-form border-top mt-3 pt-3";

  const title = makeText("p", "small fw-bold mb-2", "로컬 음원 파일 수동 등록");
  const file = document.createElement("input");
  file.type = "file";
  file.accept = ".mp3,.ogg,.flac,audio/mpeg,audio/ogg,audio/flac";
  file.className = "form-control form-control-sm mb-2";
  file.required = true;

  const row = document.createElement("div");
  row.className = "d-flex flex-wrap align-items-center justify-content-between gap-2";

  const loudnormWrapper = document.createElement("label");
  loudnormWrapper.className = "form-check small mb-0";
  const loudnorm = document.createElement("input");
  loudnorm.type = "checkbox";
  loudnorm.className = "form-check-input";
  loudnorm.checked = true;
  const loudnormText = document.createElement("span");
  loudnormText.className = "form-check-label ms-1";
  loudnormText.textContent = "Loudness 정규화 (-16 LUFS)";
  loudnormWrapper.append(loudnorm, loudnormText);

  const submit = makeText("button", "btn btn-sm btn-primary", "음원 등록");
  submit.type = "submit";
  row.append(loudnormWrapper, submit);
  form.append(title, file, row);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submit.disabled = true;
    submit.textContent = loudnorm.checked ? "등록·정규화 중…" : "등록 중…";
    const body = new FormData();
    body.append("track_id", item.track_id);
    body.append("apply_loudnorm", String(loudnorm.checked));
    body.append("file", file.files[0]);
    try {
      const result = await request("/api/media/upload", { method: "POST", body });
      await Promise.all([
        loadReviewList(),
        loadMediaLibrary(),
        loadPlaylistBuilder(elements.playlistSelect.value),
      ]);
      const normLabel = result?.loudnorm_applied ? " (Loudness 정규화 완료)" : "";
      showNotice(`'${item.title}' 음원이 등록되었습니다${normLabel}.`);
    } catch (error) {
      showError(error);
    } finally {
      submit.disabled = false;
      submit.textContent = "음원 등록";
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
    showNotice(decision === "APPROVE" ? "신청곡을 승인했습니다. 아래에서 yt-dlp로 받거나 파일을 등록할 수 있습니다." : "신청곡을 반려했습니다.");
  } catch (error) {
    showError(error);
  }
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
  elements.playlistSaveButton.disabled = disabled;
  elements.playlistActivateButton.disabled = disabled || !hasTracks;
  elements.playlistPlayButton.disabled = disabled || !hasTracks;
  elements.playlistEditButton.disabled = disabled;
  elements.playlistDeleteButton.disabled = disabled;
  elements.playlistAddTrack.disabled = disabled || !readyTracks.length;
  elements.playlistDirtyBadge.classList.toggle("d-none", !hasUnsavedPlaylistChanges());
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
  elements.playlistDuration.textContent = `${editingTrackIds.length}곡 · 총 ${formatTime(seconds)}`;
  if (!editingTrackIds.length) {
    elements.playlistQueue.innerHTML = '<p class="small text-secondary mb-0">아직 편성된 곡이 없습니다.</p>';
    updatePlaylistActionState();
    return;
  }
  elements.playlistQueue.replaceChildren(...editingTrackIds.map((trackId, index) => {
    const track = tracksById.get(trackId);
    const duration = track?.duration_seconds || 0;
    const durationSuffix = duration > 0 ? ` (${formatTime(duration)})` : "";
    const row = document.createElement("div");
    row.className = "playlist-queue-item";
    const label = makeText("span", "small", `${index + 1}. ${track?.title || "알 수 없는 곡"}${durationSuffix}`);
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
  updatePlaylistActionState();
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
      loadPlaylistBuilder(elements.playlistSelect.value),
    ]);
    if (uploaded?.track_id) {
      elements.readyTrackSelect.value = uploaded.track_id;
    }
    const normLabel = uploaded?.loudnorm_applied ? " (Loudness 정규화 완료)" : "";
    showNotice(`'${uploadedTitle}' 음원이 바로 등록되었습니다${normLabel}.`);
  } catch (error) {
    showError(error);
  } finally {
    elements.directUploadSubmit.disabled = false;
    elements.directUploadSubmit.textContent = "파일 등록";
  }
});

elements.directYtDlpForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  elements.directYtDlpSubmit.disabled = true;
  elements.directYtDlpSubmit.textContent = "다운로드 중…";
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
    elements.directYtDlpForm.reset();
    elements.directYtDlpApplyLoudnorm.checked = true;
    await Promise.all([
      loadReviewList(),
      loadMediaLibrary(),
      loadPlaylistBuilder(elements.playlistSelect.value),
    ]);
    if (result?.track_id) {
      elements.readyTrackSelect.value = result.track_id;
    }
    const normLabel = result?.loudnorm_applied ? " (Loudness 정규화 완료)" : "";
    showNotice(`'${requestedTitle}' 음원을 yt-dlp로 내려받았습니다${normLabel}.`);
  } catch (error) {
    showError(error);
  } finally {
    elements.directYtDlpSubmit.disabled = false;
    elements.directYtDlpSubmit.textContent = "⬇ yt-dlp 받기";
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
    await loadPlaylistBuilder(created.id);
    showNotice(`플레이리스트 '${created.name}'을(를) 만들었습니다.`);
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
  if (!trackId) return;
  if (editingTrackIds.includes(trackId)) {
    showNotice("이미 이 플레이리스트에 들어 있는 곡입니다.", "warning");
    return;
  }
  editingTrackIds.push(trackId);
  renderPlaylistQueue();
});

async function savePlaylistItems(playlist) {
  await request(`/api/playlists/${playlist.id}/items`, {
    method: "PUT",
    body: JSON.stringify({ track_ids: editingTrackIds }),
  });
}

elements.playlistSaveButton.addEventListener("click", async () => {
  const playlist = currentPlaylist();
  if (!playlist) return;
  try {
    await savePlaylistItems(playlist);
    await loadPlaylistBuilder(playlist.id);
    showNotice(`'${playlist.name}' 재생 순서를 저장했습니다.`);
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

elements.playlistPlayButton.addEventListener("click", async () => {
  const playlist = currentPlaylist();
  if (!playlist) return;
  elements.playlistPlayButton.disabled = true;
  try {
    if (hasUnsavedPlaylistChanges()) {
      await savePlaylistItems(playlist);
    }
    const state = await request(`/api/playlists/${playlist.id}/play`, {
      method: "POST",
    });
    render(state);
    await loadPlaylistBuilder(playlist.id);
    showNotice(`'${playlist.name}' 재생을 시작했습니다.`);
  } catch (error) {
    showError(error);
  } finally {
    updatePlaylistActionState();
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

function createScheduleEditForm(schedule) {
  const form = document.createElement("form");
  form.className = "inline-schedule-form border-top mt-3 pt-3 d-none";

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
  nameCol.append(nameLabel, nameInput);

  const startCol = document.createElement("div");
  startCol.className = "col-6 col-md-3";
  const startLabel = makeText("label", "form-label small mb-1", "시작");
  const startInput = document.createElement("input");
  startInput.className = "form-control form-control-sm";
  startInput.type = "time";
  startInput.value = schedule.start_time.slice(0, 5);
  startInput.required = true;
  startCol.append(startLabel, startInput);

  const endCol = document.createElement("div");
  endCol.className = "col-6 col-md-3";
  const endLabel = makeText("label", "form-label small mb-1", "종료");
  const endInput = document.createElement("input");
  endInput.className = "form-control form-control-sm";
  endInput.type = "time";
  endInput.value = schedule.end_time.slice(0, 5);
  endInput.required = true;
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
  volCol.append(volLabel, volInput);

  const daysCol = document.createElement("div");
  daysCol.className = "col-12";
  const daysWrap = document.createElement("div");
  daysWrap.className = "d-flex flex-wrap gap-3";
  const dayCheckboxes = weekdayLabels.map((label, dayIndex) => {
    const wrapper = document.createElement("label");
    wrapper.className = "form-check small";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.className = "form-check-input";
    checkbox.checked = schedule.weekdays.includes(dayIndex);
    const text = document.createElement("span");
    text.className = "ms-1";
    text.textContent = label;
    wrapper.append(checkbox, text);
    daysWrap.append(wrapper);
    return checkbox;
  });
  daysCol.append(daysWrap);

  const actionsCol = document.createElement("div");
  actionsCol.className = "col-12 d-flex gap-2 mt-2";
  const saveButton = makeText("button", "btn btn-sm btn-primary", "수정 저장");
  saveButton.type = "submit";
  const cancelButton = makeText("button", "btn btn-sm btn-outline-secondary", "취소");
  cancelButton.type = "button";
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

    const editForm = createScheduleEditForm(schedule);

    const controls = document.createElement("div");
    controls.className = "d-flex flex-wrap align-items-center gap-2 mt-3";
    const toggle = makeText("button", "btn btn-sm btn-outline-info", schedule.is_enabled ? "사용 중지" : "다시 사용");
    toggle.type = "button";
    toggle.addEventListener("click", () => updateSchedule(schedule.id, { is_enabled: !schedule.is_enabled }));
    const edit = makeText("button", "btn btn-sm btn-outline-light", "수정");
    edit.type = "button";
    edit.addEventListener("click", () => editForm.classList.toggle("d-none"));

    const remove = makeText("button", "btn btn-sm btn-outline-danger", "삭제");
    remove.type = "button";
    const confirmDelete = makeText("button", "btn btn-sm btn-danger d-none", "정말 삭제");
    confirmDelete.type = "button";
    const cancelDelete = makeText("button", "btn btn-sm btn-outline-secondary d-none", "취소");
    cancelDelete.type = "button";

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

    controls.append(toggle, edit, remove, confirmDelete, cancelDelete);
    article.append(controls, editForm);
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

async function refreshPlayer({ silent = false } = {}) {
  if (!silent) {
    elements.playerRefreshButton.disabled = true;
    elements.playerRefreshButton.textContent = "확인 중…";
  }
  try {
    render(await request("/api/player/status", { silent }));
  } catch (error) {
    try {
      const health = await request("/api/player/health", { silent: true });
      renderConnection(health.backend, health.connected);
    } catch {
      renderConnection("mpd", false);
    }
    if (!silent) {
      showError(error);
    }
  } finally {
    if (!silent) {
      elements.playerRefreshButton.disabled = false;
      elements.playerRefreshButton.textContent = "상태 새로고침";
    }
  }
}

elements.playerRefreshButton.addEventListener("click", () => refreshPlayer({ silent: false }));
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
    const state = await request("/api/player/operations", { silent: true });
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
    const { controls, playback } = await request("/api/player/operations/history", { silent: true });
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
    showNotice(enabled ? "비상 정지가 활성화되었습니다." : "비상 정지가 해제되었습니다.");
  } catch (error) {
    showError(error);
  } finally {
    emergencyStop.disabled = false;
    await Promise.all([refreshOperations(), refreshPlayer({ silent: true }), refreshOperationsHistory()]);
  }
}

emergencyStop.addEventListener("click", () => changeEmergency(true));
emergencyRelease.addEventListener("click", () => {
  if (window.confirm("비상 정지를 해제하면 예약 재생이 가능해집니다. 해제할까요?")) changeEmergency(false);
});
operationsHistory.parentElement.addEventListener("toggle", () => {
  if (operationsHistory.parentElement.open) refreshOperationsHistory();
});

elements.reviewFilters.addEventListener("click", (event) => {
  const button = event.target.closest("[data-review-filter]");
  if (!button) return;
  activeReviewFilter = button.dataset.reviewFilter;
  renderReviewList();
});

const tabButtons = [...document.querySelectorAll("#admin-menu [data-tab]")];
const tabPanels = [...document.querySelectorAll("[data-tab-panel]")];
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

  if (updateHash && window.location.hash !== `#${validTab}`) {
    window.history.replaceState(null, "", `#${validTab}`);
  }
}

tabButtons.forEach((button, index) => {
  button.addEventListener("click", () => activateTab(button.dataset.tab));
  button.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
    event.preventDefault();
    const offset = event.key === "ArrowRight" ? 1 : -1;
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

refreshOperations();
window.setInterval(refreshOperations, 5000);
refreshPlayer({ silent: true });
window.setInterval(() => refreshPlayer({ silent: true }), 5000);
window.setInterval(() => {
  if (
    lastPlayerState?.playback_state === "playing" &&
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
loadSchedules();
