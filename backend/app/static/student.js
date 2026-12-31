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
const nowReactionsBox = document.querySelector("#now-reactions");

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

/* ---------- 탭 (인기 신청곡 · 재생 목록 · 내 신청 · Wish List) ---------- */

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
  button.addEventListener("click", async () => {
    showTab(button.dataset.studentTab);
    // 재생 목록은 이때 읽으므로, 다 그린 뒤에 아래에서 목록 위치로 옮김
    if (button.dataset.studentTab === "queue") await loadNowPlaying();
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
  if (item.taken_off) return makeStatus("빠진 노래", "is-muted");
  if (item.status === "APPROVED" && item.media_status === "READY") return makeStatus("재생 준비 완료", "is-success");
  if (item.status === "APPROVED") return makeStatus("승인 · 음원 준비 중", "is-info");
  return makeText("span", `request-status-${item.status.toLowerCase()}`, statusLabels[item.status] || item.status);
}

/* 승인된 내 신청곡 빼기: 지금 나오는 노래여도 뺄 수 있고, 그때는 다음 노래로 넘어감 */
function makeWithdraw(item) {
  const button = makeButton("btn btn-sm btn-outline-danger mt-2 d-flex", "trash3", "노래 빼기");
  button.addEventListener("click", async () => {
    if (!window.confirm(`'${item.title}' 노래를 뺄까요?\n\n재생 목록에서 빠지고, 지금 나오는 중이면 다음 노래로 넘어가요.\n다시 들으려면 새로 신청해야 해요.`)) return;
    button.disabled = true;
    try {
      const { removed } = await apiRequest(`/api/requests/${item.id}/withdraw`, { method: "POST" });
      showMessage(
        removed
          ? `'${item.title}' 노래를 뺐어요.`
          : "내 신청만 뺐어요. 다른 친구도 신청한 노래라서 계속 나와요.",
        "success",
      );
      await Promise.all([loadRequests(), loadCommunityRequests(), loadNowPlaying()]);
    } catch (error) {
      showMessage(error.message);
      button.disabled = false;
    }
  });
  return button;
}

/* 빠진 노래를 주소를 다시 넣지 않고 신청하기. 전에 적은 메모도 그대로 보냄 */
function makeRequestAgain(item) {
  const button = makeButton("btn btn-sm btn-primary", "arrow-repeat", "재신청하기");
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      await apiRequest("/api/requests", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          youtube_url: item.youtube_url,
          title: item.title,
          artist_or_channel: item.artist_or_channel,
          comment: item.comment,
        }),
      });
      showMessage(`'${item.title}' 노래를 다시 신청했어요. 승인되면 재생 목록에 들어가요.`, "success");
      await Promise.all([loadRequests(), loadCommunityRequests()]);
    } catch (error) {
      showMessage(error.message);
      button.disabled = false;
    }
  });
  return button;
}

/* 빠졌거나 반려된 신청을 내 목록에서만 지우기 */
const finishedBar = document.querySelector("#finished-bar");
const finishedSummary = document.querySelector("#finished-summary");
const clearFinishedButton = document.querySelector("#clear-finished-button");
let finishedRequests = [];

async function clearFinished(items, button) {
  button.disabled = true;
  try {
    const { cleared } = await apiRequest("/api/requests/me/clear", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ request_ids: items.map((item) => item.id) }),
    });
    // 그사이 관리자가 다시 넣은 노래는 지우지 않고 남음
    if (!cleared) showMessage("다시 재생 목록에 들어간 노래라서 지우지 않았어요.", "success");
    else if (items.length === 1) showMessage(`'${items[0].title}' 노래를 목록에서 지웠어요.`, "success");
    else showMessage(`${cleared}곡을 목록에서 지웠어요.`, "success");
    await loadRequests();
  } catch (error) {
    showMessage(error.message);
  } finally {
    button.disabled = false;
  }
}

function describeFinished(items) {
  const removed = items.filter((item) => item.taken_off).length;
  const rejected = items.length - removed;
  return [removed && `빠진 노래 ${removed}곡`, rejected && `반려된 신청 ${rejected}곡`].filter(Boolean).join(" · ");
}

function renderFinishedBar(items) {
  finishedRequests = items.filter((item) => item.status === "REJECTED");
  finishedBar.hidden = !finishedRequests.length;
  finishedSummary.textContent = describeFinished(finishedRequests);
}

clearFinishedButton.addEventListener("click", () => {
  const items = finishedRequests;
  if (!window.confirm(`내 신청 목록에서 지울까요?\n${describeFinished(items)}\n\n승인을 기다리거나 재생 목록에 있는 노래는 그대로 있어요.\n지운 노래를 다시 듣고 싶으면 새로 신청하면 돼요.`)) return;
  clearFinished(items, clearFinishedButton);
});

function renderRequests(items) {
  updateCount("mine", items.length);
  renderFinishedBar(items);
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
    if (item.taken_off) body.append(makeNote("info-circle", item.reject_reason));
    else if (item.reject_reason) body.append(makeNote("x-octagon-fill", `반려 사유 · ${item.reject_reason}`, "danger"));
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
    if (item.status === "APPROVED") body.append(makeWithdraw(item));
    if (item.status === "REJECTED") {
      const actions = document.createElement("div");
      actions.className = "d-flex flex-wrap gap-2 mt-2";
      if (item.taken_off && item.youtube_url) actions.append(makeRequestAgain(item));
      const clear = makeButton("btn btn-sm btn-outline-secondary", "eraser-fill", "목록에서 지우기");
      clear.addEventListener("click", () => clearFinished([item], clear));
      actions.append(clear);
      body.append(actions);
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

/* 아쉬워요: 많이 모이면 노래가 빠짐. 몇 명이 눌렀는지는 서버가 관리자에게만 알려 줌 */
function paintDislike(button, disliked, requestedByMe, count = null) {
  button.querySelector("span").textContent = count === null ? "아쉬워요" : `아쉬워요 ${count}`;
  button.querySelector(".bi").className = `bi bi-heartbreak${disliked ? "-fill" : ""}`;
  button.classList.toggle("is-disliked", disliked);
  button.setAttribute("aria-pressed", String(disliked));
  button.disabled = requestedByMe;
  button.title = requestedByMe
    ? "내가 신청한 곡이에요"
    : disliked ? "아쉬워요 취소" : "아쉬워요가 많이 모이면 노래가 빠져요";
}

async function sendDislike(trackId, title, disliked) {
  const saved = await apiRequest(`/api/requests/tracks/${trackId}/dislike`, {
    method: disliked ? "PUT" : "DELETE",
  });
  if (saved.removed) showMessage(`아쉬워요가 많이 모여서 '${title}' 노래가 빠졌어요.`, "success");
  return saved;
}

/* 좋아요 · 아쉬워요: 누르면 켜지고 다시 누르면 꺼지고, 하나를 누르면 다른 하나는 꺼짐.
   내가 신청한 곡은 이미 좋아요 한 명으로 세어져 있어 눌러 둔 채로 둠 */
function makeReactions(item, heartLabel = "") {
  const heart = makeButton("btn btn-sm heart-btn", "heart", `${heartLabel}${item.like_count}`);
  const icon = heart.querySelector(".bi");
  const count = heart.querySelector("span");
  const dislike = makeButton("btn btn-sm dislike-btn", "heartbreak", "아쉬워요");

  function paint({
    like_count: likeCount, liked_by_me: liked, disliked_by_me: disliked, dislike_count: dislikeCount,
  }) {
    icon.className = `bi bi-${liked ? "heart-fill" : "heart"}`;
    count.textContent = `${heartLabel}${likeCount}`;
    heart.disabled = item.requested_by_me;
    heart.classList.toggle("is-liked", liked);
    heart.setAttribute("aria-pressed", String(liked));
    heart.title = item.requested_by_me
      ? "내가 신청한 곡이에요"
      : liked ? "좋아요 취소" : "좋아요";
    heart.setAttribute("aria-label", `${item.title} 좋아요 · ${likeCount}명`);
    paintDislike(dislike, disliked, item.requested_by_me, dislikeCount);
    dislike.setAttribute("aria-label", `${item.title} 아쉬워요`);
  }

  paint(item);
  let saving = false;

  // 다른 사람이 누른 것 반영. 내가 누른 것을 저장하는 중이면 그 결과를 기다림
  function update({ requested_by_me, like_count, liked_by_me, disliked_by_me, dislike_count }) {
    if (saving) return;
    Object.assign(item, { requested_by_me, like_count, liked_by_me, disliked_by_me, dislike_count });
    paint(item);
  }

  // 바로 바뀌어 보이게 하고, 순서는 다음에 새로고침할 때 바꿔서 누른 곡이 갑자기 움직이지 않게 함
  async function save(liked, disliked, send) {
    if (saving) return;
    saving = true;
    skipOlderStatus();
    const dislikeCount = item.dislike_count === null
      ? null : item.dislike_count + Number(disliked) - Number(item.disliked_by_me);
    paint({
      like_count: item.like_count + Number(liked) - Number(item.liked_by_me),
      liked_by_me: liked,
      disliked_by_me: disliked,
      dislike_count: dislikeCount,
    });
    try {
      const saved = await send();
      Object.assign(item, {
        like_count: saved.like_count, liked_by_me: saved.liked_by_me,
        disliked_by_me: disliked, dislike_count: dislikeCount,
      });
      if (saved.removed) await loadCommunityRequests();
    } catch (error) {
      showMessage(error.message);
    } finally {
      paint(item);
      saving = false;
      skipOlderStatus();
      loadNowPlaying();
    }
  }

  heart.addEventListener("click", () => {
    const liked = !item.liked_by_me;
    save(liked, liked ? false : item.disliked_by_me, () => apiRequest(
      `/api/requests/tracks/${item.track_id}/like`, { method: liked ? "PUT" : "DELETE" },
    ));
  });
  dislike.addEventListener("click", () => {
    const disliked = !item.disliked_by_me;
    save(disliked ? false : item.liked_by_me, disliked,
      () => sendDislike(item.track_id, item.title, disliked));
  });

  const reactions = document.createElement("div");
  reactions.className = "reactions";
  reactions.append(heart, dislike);
  return { element: reactions, update };
}

/* 지금 나오는 노래의 반응이 바뀌면 목록에 있는 같은 노래도 함께 바꾸려고 기억해 둠 */
const communityReactions = new Map();

function renderCommunityList(items) {
  communityReactions.clear();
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

    const reactions = makeReactions(item);
    communityReactions.set(item.track_id, reactions);
    row.append(
      rank,
      makeCover(item.title, youtubeIdFromUrl(item.youtube_url)),
      makeTrackMain(item.title, item.artist_or_channel || "가수·채널 미입력", statusLine),
      reactions.element,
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

/* 지금 나오는 노래의 좋아요 · 아쉬워요 */
let nowReactions = null;

function renderNowReactions(reactions, title) {
  if (reactions && nowReactions?.trackId === reactions.track_id) {
    nowReactions.update(reactions);
  } else {
    nowReactions = reactions && {
      trackId: reactions.track_id,
      ...makeReactions({ ...reactions, title }, "좋아요 "),
    };
    nowReactionsBox.replaceChildren(...(nowReactions ? [nowReactions.element] : []));
  }
  if (reactions) communityReactions.get(reactions.track_id)?.update(reactions);
}

/* 지금 재생 목록: 보기만 하고, 탭을 열어 둔 동안에만 읽음 */
const queueList = document.querySelector("#queue-list");
let queueItems = [];
let queueVersion = null;
let queueShown = null;

function showQueueNote(icon, message) {
  if (queueShown === message) return;
  queueShown = message;
  queueList.replaceChildren(makeEmpty(icon, message));
}

/* 나올 순서대로 나눔. 랜덤 재생이면 바로 다음 곡까지만 순서를 알 수 있음 */
function queueOrder(items, state) {
  const all = items.map((_, index) => index);
  const requests = all
    .filter((index) => index !== state.current_index && items[index].request_priority > 0)
    .sort((a, b) => items[b].request_priority - items[a].request_priority);
  if (!state.shuffle) {
    const again = state.repeat_mode === "all" ? all.slice(0, state.current_index) : [];
    return { requests, inOrder: [...all.slice(state.current_index), ...again], random: [] };
  }
  const inOrder = [...new Set([state.current_index, ...requests, state.next_index])]
    .filter((index) => items[index]);
  return { requests, inOrder, random: all.filter((index) => !inOrder.includes(index)) };
}

function renderQueue(items, state) {
  const { requests, inOrder, random } = queueOrder(items, state);
  const makeQueueRow = (index) => {
    const item = items[index];
    const row = document.createElement("div");
    row.className = "track-row";
    row.append(makeCover(item.title, item.youtube_video_id, "sm"), makeTrackMain(item.title, item.artist));
    if (index === state.current_index) {
      row.setAttribute("aria-current", "true");
      row.append(makeText("span", "queue-next", state.playback_state === "playing" ? "재생 중" : "잠깐 멈춤"));
    }
    if (requests.includes(index)) {
      row.append(makeText("span", "queue-request", `신청곡 ${requests.indexOf(index) + 1}`));
    }
    if (index === state.next_index) {
      row.append(makeText("span", "queue-next", index === state.current_index ? "한 번 더" : "다음 곡"));
    }
    row.append(makeText("span", "track-meta", item.duration_seconds ? formatTime(item.duration_seconds) : ""));
    return row;
  };
  queueList.replaceChildren(
    ...inOrder.map(makeQueueRow),
    ...(random.length ? [makeText("p", "queue-divider", "그다음은 아래 노래가 랜덤으로 나와요")] : []),
    ...random.map(makeQueueRow),
  );
}

async function updateQueue(state, active, turn) {
  if (queueList.closest("[data-student-panel]").hidden) return;
  if (!active || !state.queue_length) {
    showQueueNote("music-note-list", "지금은 나오는 노래가 없어요. 노래가 시작되면 여기에 보여요.");
    return;
  }
  const version = `${state.backend}:${state.queue_version}:${state.queue_length}`;
  if (queueVersion !== version) {
    const { items } = await apiRequest("/api/player/queue");
    if (turn < statusShown) return;
    queueItems = items;
    queueVersion = version;
    queueShown = null;
  }
  const shown = [
    version, state.current_index, state.next_index, state.playback_state, state.shuffle, state.repeat_mode,
  ].join(":");
  if (queueShown === shown) return;
  queueShown = shown;
  renderQueue(queueItems, state);
}

/* 늦게 도착한 옛 상태가 새 화면을 덮지 않게, 물어본 순서를 세어 둠 */
let statusAsked = 0;
let statusShown = 0;

function skipOlderStatus() {
  statusShown = statusAsked + 1;
}

const playStateLabels = { playing: "지금 교실에서 재생 중", paused: "잠깐 멈춤" };

async function loadNowPlaying() {
  statusAsked += 1;
  const turn = statusAsked;
  try {
    const state = await apiRequest("/api/player/status");
    if (turn < statusShown) return;
    statusShown = turn;
    const track = state.current_track;
    const active = (state.playback_state === "playing" || state.playback_state === "paused") && track?.title;
    miniPlayer.classList.toggle("d-none", !active);
    document.body.classList.toggle("has-mini-player", Boolean(active));
    document.body.classList.toggle("is-playing", state.playback_state === "playing");
    const queueReady = updateQueue(state, active, turn).catch(() => {
      showQueueNote("wifi-off", "재생 목록을 불러오지 못했어요. 잠시 뒤 다시 불러올게요.");
    });
    if (!active) return queueReady;
    renderSkipVote(state.skip_vote, state.playback_state === "playing");
    renderNowReactions(state.reactions, track.title);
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
    await queueReady;
  } catch {
    if (turn < statusShown) return;
    miniPlayer.classList.add("d-none");
    document.body.classList.remove("has-mini-player");
    showQueueNote("wifi-off", "재생 목록을 불러오지 못했어요. 잠시 뒤 다시 불러올게요.");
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

/* 친구들이 누른 좋아요와 투표가 바로 보이게 자주 읽고, 화면을 안 보고 있을 때는 쉼 */
window.setInterval(() => {
  if (!document.hidden) loadNowPlaying();
}, 3000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) loadNowPlaying();
});
