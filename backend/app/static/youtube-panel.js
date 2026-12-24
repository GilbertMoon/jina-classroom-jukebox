/* 학생 화면: 사이트 안에서 YouTube 노래 찾기 (ui.js · student.js 다음에 읽힘) */

const ytPanel = document.querySelector("#yt-panel");
const ytShortcut = document.querySelector("#youtube-shortcut");
const ytQuery = document.querySelector("#yt-query");
const ytSearchButton = document.querySelector("#yt-search-button");
const ytPlayer = document.querySelector("#yt-player");
const ytStatus = document.querySelector("#yt-status");
const ytResults = document.querySelector("#yt-results");
const ytWideScreen = window.matchMedia("(min-width: 992px)");
const ytBackground = [...document.querySelectorAll(".student-topbar, .app-sidebar, .student-main, .bottom-tabbar, #mini-player")];

/* 휴대폰에서는 칸이 화면을 다 덮으므로 뒤쪽 화면은 눌리지 않게 함 */
function syncYtBackground() {
  const covered = !ytPanel.hidden && !ytWideScreen.matches;
  ytBackground.forEach((element) => { element.inert = covered; });
}

function openYtPanel() {
  ytPanel.hidden = false;
  document.body.classList.add("has-yt-panel");
  syncYtBackground();
  ytQuery.focus();
}

function stopYtPreview() {
  ytPlayer.hidden = true;
  ytPlayer.replaceChildren();
  ytResults.querySelector(".is-previewing")?.classList.remove("is-previewing");
}

function closeYtPanel() {
  stopYtPreview();
  ytPanel.hidden = true;
  document.body.classList.remove("has-yt-panel");
  syncYtBackground();
  ytShortcut.focus();
}

function playYtPreview(item, row) {
  stopYtPreview();
  const frame = document.createElement("iframe");
  frame.title = `미리 듣기: ${item.title}`;
  frame.allow = "autoplay; encrypted-media; fullscreen";
  frame.referrerPolicy = "strict-origin-when-cross-origin";
  frame.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(item.video_id)}?autoplay=1&playsinline=1&rel=0`;
  ytPlayer.append(frame);
  ytPlayer.hidden = false;
  row.classList.add("is-previewing");
}

function chooseYtVideo(item) {
  youtubeUrlInput.value = `https://www.youtube.com/watch?v=${item.video_id}`;
  // 주소를 직접 붙여 넣은 것과 똑같이 그림 · 제목 · 가수가 채워짐
  youtubeUrlInput.dispatchEvent(new Event("input", { bubbles: true }));
  closeYtPanel();
  form.scrollIntoView({ block: "center" });
}

function makeYtItem(item) {
  const row = document.createElement("div");
  row.className = "yt-item";

  const thumb = document.createElement("button");
  thumb.type = "button";
  thumb.className = "yt-thumb";
  thumb.title = "미리 듣기";
  thumb.setAttribute("aria-label", `${item.title} 미리 듣기`);
  thumb.append(makeCover(item.title, item.video_id), makeIcon("play-fill"));
  if (item.duration_seconds) thumb.append(makeText("span", "yt-time", formatYtTime(item.duration_seconds)));
  thumb.addEventListener("click", () => playYtPreview(item, row));

  const choose = makeButton("btn btn-sm btn-outline-light", "", "고르기");
  choose.setAttribute("aria-label", `${item.title} 고르기`);
  choose.addEventListener("click", () => chooseYtVideo(item));

  row.append(thumb, makeTrackMain(item.title, item.channel), choose);
  return row;
}

function formatYtTime(seconds) {
  if (seconds < 3600) return formatTime(seconds);
  const minutes = Math.floor((seconds % 3600) / 60);
  return `${Math.floor(seconds / 3600)}:${String(minutes).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}

document.querySelector("#yt-search-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const query = ytQuery.value.trim();
  if (!query || ytSearchButton.disabled) return;
  stopYtPreview();
  ytResults.replaceChildren();
  ytStatus.textContent = "노래를 찾고 있어요…";
  ytSearchButton.disabled = true;
  try {
    const { items } = await apiRequest("/api/media/youtube-search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query }),
    });
    ytResults.append(...items.map(makeYtItem));
    ytStatus.textContent = items.length ? "" : "찾은 노래가 없어요. 다른 말로 검색해 보세요.";
  } catch (error) {
    ytStatus.textContent = `${error.message} 맨 아래에서 YouTube를 직접 열 수도 있어요.`;
  } finally {
    ytSearchButton.disabled = false;
  }
});

ytShortcut.addEventListener("click", (event) => {
  if (event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  if (ytPanel.hidden) openYtPanel();
  else closeYtPanel();
});
document.querySelector("#yt-close").addEventListener("click", closeYtPanel);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !ytPanel.hidden) closeYtPanel();
});
ytWideScreen.addEventListener("change", syncYtBackground);
