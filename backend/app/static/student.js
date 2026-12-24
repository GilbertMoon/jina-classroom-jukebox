/* 학생 화면 (ui.js 의 makeText · makeCover · makeButton 등을 씀) */

const csrfToken = document.querySelector('meta[name="csrf-token"]').content;
const form = document.querySelector("#song-request-form");
const list = document.querySelector("#request-list");
const alertBox = document.querySelector("#student-alert");
const submitButton = document.querySelector("#request-button");
const wishButton = document.querySelector("#wish-button");
const wishList = document.querySelector("#wish-list");
const communityList = document.querySelector("#community-list");
const youtubeUrlInput = document.querySelector("#youtube-url");
const titleInput = document.querySelector("#title");
const artistInput = document.querySelector("#artist");
const commentInput = document.querySelector("#comment");
const previewCover = document.querySelector("#preview-cover");
const previewCaption = document.querySelector("#preview-caption");
const miniPlayer = document.querySelector("#mini-player");
const skipButton = document.querySelector("#skip-vote");

const statusLabels = {
  PENDING: "승인 대기",
  APPROVED: "승인",
  REJECTED: "반려",
};

/* ---------- 공용 ---------- */

function makeYoutubeLink(href) {
  const link = document.createElement("a");
  link.href = href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.className = "item-link";
  link.append(makeIcon("youtube"), makeText("span", "", "YouTube에서 보기"));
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

function updateCount(name, count) {
  document.querySelectorAll(`[data-count="${name}"]`).forEach((chip) => {
    chip.textContent = String(count);
    chip.classList.toggle("d-none", count <= 0);
  });
}

let messageTimer = null;

function showMessage(message, type = "danger") {
  window.clearTimeout(messageTimer);
  alertBox.textContent = message;
  alertBox.className = `alert alert-${type}`;
  if (type === "success") {
    messageTimer = window.setTimeout(() => alertBox.classList.add("d-none"), 4500);
  }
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
  return `요청을 처리하지 못했습니다. (HTTP ${statusCode})`;
}

async function apiRequest(url, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (options.method && options.method !== "GET") {
    headers["X-CSRF-Token"] = csrfToken;
  }
  const response = await fetch(url, { ...options, headers });
  const payload = response.status === 204 ? null : await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(extractErrorMessage(payload, response.status));
  return payload;
}

/* ---------- 탭 (인기 신청곡 · 내 신청 · Wish List) ---------- */

const tabButtons = [...document.querySelectorAll("[data-student-tab]")];

/* 관리자가 휴대폰으로 볼 때 위쪽 메뉴에서 「노래 신청」이 바로 보이게 함 */
document.querySelector("#admin-menu .is-active")?.scrollIntoView({ block: "nearest", inline: "center" });
const tabPanels = [...document.querySelectorAll("[data-student-panel]")];

function showTab(name) {
  tabButtons.forEach((button) => {
    const active = button.dataset.studentTab === name;
    button.classList.toggle("is-active", active);
    if (button.getAttribute("role") === "tab") button.setAttribute("aria-selected", String(active));
    else button.setAttribute("aria-current", active ? "page" : "false");
  });
  tabPanels.forEach((panel) => {
    panel.hidden = panel.dataset.studentPanel !== name;
  });
}

tabButtons.forEach((button) => {
  button.addEventListener("click", () => {
    showTab(button.dataset.studentTab);
    // 휴대폰 아래 탭은 목록이 화면 밖에 있을 수 있어 목록 위치로 옮겨 줌
    if (button.closest(".bottom-tabbar")) {
      document.querySelector(`[data-student-panel="${button.dataset.studentTab}"]`)
        .scrollIntoView({ block: "start" });
    }
  });
});

/* ---------- 신청 칸 미리보기 ---------- */

let previewVideoId = null;

function updatePreview() {
  const videoId = youtubeIdFromUrl(youtubeUrlInput.value);
  const title = titleInput.value.trim();
  if (videoId !== previewVideoId) {
    previewVideoId = videoId;
    paintCover(previewCover, title || "♪", videoId);
  } else {
    setCoverColors(previewCover, title || "♪");
    previewCover.dataset.initial = (title || "♪").charAt(0).toUpperCase();
  }
  if (videoId) {
    previewCaption.textContent = title ? `${title}${artistInput.value.trim() ? ` · ${artistInput.value.trim()}` : ""}` : "곡 제목도 적어 주세요";
  } else {
    previewCaption.textContent = youtubeUrlInput.value.trim()
      ? "YouTube 주소가 맞는지 확인해 주세요"
      : "YouTube 주소를 넣으면 앨범 그림이 보여요";
  }
}

[youtubeUrlInput, titleInput, artistInput].forEach((input) => input.addEventListener("input", updatePreview));

bindSongMetadata(
  youtubeUrlInput, titleInput, artistInput,
  document.querySelector("#song-metadata-feedback"), updatePreview,
);

/* ---------- 내 신청 ---------- */

function requestStatus(item) {
  if (item.status === "APPROVED" && item.media_status === "READY") return makeStatus("재생 준비 완료", "is-success");
  if (item.status === "APPROVED") return makeStatus("승인 · 음원 준비 중", "is-info");
  return makeText("span", `request-status-${item.status.toLowerCase()}`, statusLabels[item.status] || item.status);
}

function renderRequests(items) {
  updateCount("mine", items.length);
  if (!items.length) {
    list.replaceChildren(makeEmpty("music-note-beamed", "아직 신청한 노래가 없어요. 위에서 첫 곡을 신청해 보세요!"));
    return;
  }
  list.replaceChildren(...items.map((item) => {
    const card = document.createElement("article");
    card.className = "track-card";

    const linkLine = document.createElement("div");
    linkLine.className = "mt-1";
    linkLine.append(makeYoutubeLink(item.youtube_url));

    const row = document.createElement("div");
    row.className = "track-row";
    row.append(
      makeCover(item.title, item.youtube_video_id, "lg"),
      makeTrackMain(item.title, item.artist_or_channel || "가수·채널 미입력", linkLine),
      requestStatus(item),
    );
    card.append(row);

    const body = document.createElement("div");
    body.className = "track-card-body";
    if (item.comment) body.append(makeNote("chat-quote-fill", `내 메모 · ${item.comment}`));
    if (item.reject_reason) body.append(makeNote("x-octagon-fill", `반려 사유 · ${item.reject_reason}`, "danger"));
    if (item.status === "PENDING") {
      const cancel = makeButton("btn btn-sm btn-outline-danger mt-2 d-flex", "x-lg", "신청 취소");
      cancel.addEventListener("click", async () => {
        if (!window.confirm(`'${item.title}' 신청을 취소할까요?`)) return;
        try {
          await apiRequest(`/api/requests/${item.id}`, { method: "DELETE" });
          showMessage("신청을 취소했습니다.", "success");
          await Promise.all([loadRequests(), loadCommunityRequests()]);
        } catch (error) {
          showMessage(error.message);
        }
      });
      body.append(cancel);
    }
    if (body.childElementCount) card.append(body);
    return card;
  }));
}

/* ---------- Wish List ---------- */

function renderWishList(items) {
  updateCount("wish", items.length);
  if (!items.length) {
    wishList.replaceChildren(makeEmpty("bookmark-heart", "Wish List가 비어 있어요. 나중에 신청할 곡을 담아 두세요."));
    return;
  }
  wishList.replaceChildren(...items.map((item) => {
    const row = document.createElement("div");
    row.className = "track-row";
    const linkLine = document.createElement("div");
    linkLine.append(makeYoutubeLink(item.youtube_url));
    const requestButton = makeButton("btn btn-sm btn-primary", "send-fill", "신청하기");
    requestButton.addEventListener("click", () => convertWish(item));
    const deleteButton = makeButton("btn btn-ghost icon-btn btn-sm", "trash3", "", "Wish List에서 삭제");
    deleteButton.addEventListener("click", () => deleteWish(item));
    const actions = document.createElement("div");
    actions.className = "track-actions";
    actions.append(requestButton, deleteButton);
    row.append(
      makeCover(item.title, item.youtube_video_id),
      makeTrackMain(item.title, item.artist_or_channel || "가수·채널 미입력", linkLine),
      actions,
    );
    return row;
  }));
}

/* ---------- 인기 신청곡 (차트) ---------- */

/* 좋아요: 누르면 켜지고 다시 누르면 꺼짐. 내가 신청한 곡은 이미 한 명으로 세어져 있어 눌러 둔 채로 둠 */
function makeHeart(item) {
  const heart = makeButton("btn btn-sm heart-btn", "heart", `${item.like_count}`);
  const icon = heart.querySelector(".bi");
  const count = heart.querySelector("span");

  function paint({ like_count: likeCount, liked_by_me: liked }) {
    icon.className = `bi bi-${liked ? "heart-fill" : "heart"}`;
    count.textContent = String(likeCount);
    heart.classList.toggle("is-liked", liked);
    heart.setAttribute("aria-pressed", String(liked));
    heart.title = item.requested_by_me
      ? "내가 신청한 곡이에요"
      : liked ? "좋아요 취소" : "좋아요";
    heart.setAttribute("aria-label", `${item.title} 좋아요 · ${likeCount}명`);
  }

  paint(item);
  heart.disabled = item.requested_by_me;
  let saving = false;
  heart.addEventListener("click", async () => {
    if (saving) return;
    saving = true;
    const before = { like_count: item.like_count, liked_by_me: item.liked_by_me };
    const liked = !before.liked_by_me;
    // 바로 바뀌어 보이게 하고, 순서는 다음에 새로고침할 때 바꿔서 누른 곡이 갑자기 움직이지 않게 함
    paint({ like_count: before.like_count + (liked ? 1 : -1), liked_by_me: liked });
    try {
      const saved = await apiRequest(`/api/requests/tracks/${item.track_id}/like`, {
        method: liked ? "PUT" : "DELETE",
      });
      Object.assign(item, { like_count: saved.like_count, liked_by_me: saved.liked_by_me });
      paint(item);
    } catch (error) {
      paint(before);
      showMessage(error.message);
    } finally {
      saving = false;
    }
  });
  return heart;
}

function renderCommunityList(items) {
  if (!items.length) {
    communityList.replaceChildren(makeEmpty("fire", "아직 신청곡이 없어요. 첫 번째로 신청해 보세요!"));
    return;
  }
  const ranked = items
    .map((item, index) => ({ item, index }))
    .sort((a, b) => b.item.like_count - a.item.like_count || a.index - b.index)
    .map(({ item }) => item);

  communityList.replaceChildren(...ranked.map((item, index) => {
    const row = document.createElement("div");
    row.className = "track-row";

    const rank = makeText("span", `track-rank${index < 3 ? " is-top" : ""}${index === 0 ? " is-top-1" : ""}`, String(index + 1));
    const statusLine = document.createElement("div");
    statusLine.className = "mt-1";
    statusLine.append(makeText("span", `request-status-${item.status.toLowerCase()}`, statusLabels[item.status] || item.status));

    row.append(
      rank,
      makeCover(item.title, youtubeIdFromUrl(item.youtube_url)),
      makeTrackMain(item.title, item.artist_or_channel || "가수·채널 미입력", statusLine),
      makeHeart(item),
    );
    return row;
  }));
}

/* ---------- 불러오기 ---------- */

async function loadRequests() {
  try {
    renderRequests(await apiRequest("/api/requests/me"));
  } catch (error) {
    showMessage(error.message);
  }
}

async function loadWishList() {
  try {
    renderWishList(await apiRequest("/api/wishlist/me"));
  } catch (error) {
    showMessage(error.message);
  }
}

async function loadCommunityRequests() {
  try {
    renderCommunityList(await apiRequest("/api/requests/community"));
  } catch (error) {
    showMessage(error.message);
  }
}

/* 지금 교실에서 나오는 곡: 보기만 하고, 못 읽으면 숨김 */
let skipVote = null;

function renderSkipVote(vote, playing) {
  skipVote = vote;
  skipButton.classList.toggle("d-none", !playing);
  skipButton.classList.toggle("is-voted", vote.voted_by_me);
  skipButton.setAttribute("aria-pressed", String(vote.voted_by_me));
  skipButton.querySelector('[data-bind="skip-label"]').textContent = vote.voted_by_me ? "투표했어요" : "스킵 투표";
  skipButton.querySelector('[data-bind="skip-count"]').textContent = `${vote.votes}/${vote.needed}명`;
}

skipButton.addEventListener("click", async () => {
  skipButton.disabled = true;
  try {
    const result = await apiRequest("/api/player/skip-vote", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ song: skipVote.song, wants_skip: !skipVote.voted_by_me }),
    });
    if (result.skipped) showMessage(`${result.needed}명이 눌러서 다음 노래로 넘어갔어요.`, "success");
  } catch (error) {
    showMessage(error.message);
  } finally {
    await loadNowPlaying();
    skipButton.disabled = false;
  }
});

const playStateLabels = { playing: "지금 교실에서 재생 중", paused: "잠깐 멈춤" };

async function loadNowPlaying() {
  try {
    const state = await apiRequest("/api/player/status");
    const track = state.current_track;
    const active = (state.playback_state === "playing" || state.playback_state === "paused") && track?.title;
    miniPlayer.classList.toggle("d-none", !active);
    document.body.classList.toggle("has-mini-player", Boolean(active));
    document.body.classList.toggle("is-playing", state.playback_state === "playing");
    if (!active) return;
    renderSkipVote(state.skip_vote, state.playback_state === "playing");
    miniPlayer.querySelector('[data-bind="state"]').textContent = playStateLabels[state.playback_state];
    miniPlayer.querySelector('[data-bind="track-title"]').textContent = track.title;
    miniPlayer.querySelector('[data-bind="track-artist"]').textContent = track.artist || "";
    const cover = miniPlayer.querySelector('[data-cover="current"]');
    if (cover.dataset.title !== track.title) {
      cover.dataset.title = track.title;
      paintCover(cover, track.title);
    }
    const progress = track.duration_seconds
      ? Math.min(100, (state.progress_seconds / track.duration_seconds) * 100)
      : 0;
    miniPlayer.querySelector('[data-bind="progress"]').style.width = `${progress}%`;
  } catch {
    miniPlayer.classList.add("d-none");
    document.body.classList.remove("has-mini-player");
  }
}

/* ---------- 신청 · 담기 ---------- */

function formPayload() {
  return {
    youtube_url: youtubeUrlInput.value,
    title: titleInput.value,
    artist_or_channel: artistInput.value || null,
  };
}

function resetForm() {
  form.reset();
  updatePreview();
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!form.reportValidity()) return;
  alertBox.classList.add("d-none");
  submitButton.disabled = true;
  try {
    await apiRequest("/api/requests", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...formPayload(),
        comment: commentInput.value || null,
      }),
    });
    resetForm();
    showMessage("신청곡이 승인 대기 상태로 등록되었습니다.", "success");
    await Promise.all([loadRequests(), loadCommunityRequests()]);
    showTab("mine");
  } catch (error) {
    showMessage(error.message);
  } finally {
    submitButton.disabled = false;
  }
});

wishButton.addEventListener("click", async () => {
  if (!form.reportValidity()) return;
  alertBox.classList.add("d-none");
  wishButton.disabled = true;
  try {
    await apiRequest("/api/wishlist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(formPayload()),
    });
    resetForm();
    showMessage("Wish List에 담았습니다.", "success");
    await loadWishList();
    showTab("wish");
  } catch (error) {
    showMessage(error.message);
  } finally {
    wishButton.disabled = false;
  }
});

async function convertWish(item) {
  try {
    await apiRequest(`/api/wishlist/${item.id}/request`, { method: "POST" });
    showMessage("신청곡으로 전환했습니다. Wish List에서는 제거됩니다.", "success");
    await Promise.all([loadWishList(), loadRequests(), loadCommunityRequests()]);
  } catch (error) {
    showMessage(error.message);
  }
}

async function deleteWish(item) {
  if (!window.confirm(`'${item.title}'을 Wish List에서 삭제할까요?`)) return;
  try {
    await apiRequest(`/api/wishlist/${item.id}`, { method: "DELETE" });
    showMessage("Wish List에서 삭제했습니다.", "success");
    await loadWishList();
  } catch (error) {
    showMessage(error.message);
  }
}

document.querySelector("#refresh-button").addEventListener("click", loadRequests);
document.querySelector("#wish-refresh-button").addEventListener("click", loadWishList);
document.querySelector("#community-refresh-button").addEventListener("click", loadCommunityRequests);
document.querySelector("#logout-button").addEventListener("click", async () => {
  try {
    await apiRequest("/api/auth/logout", { method: "POST" });
    window.location.assign("/login");
  } catch (error) {
    showMessage(error.message);
  }
});

updatePreview();
loadRequests();
loadWishList();
loadCommunityRequests();
loadNowPlaying();
window.setInterval(loadNowPlaying, 10000);
