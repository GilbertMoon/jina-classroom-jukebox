/* 관리자 · 학생 화면이 함께 쓰는 화면 도우미 (dashboard.js · student.js 보다 먼저 읽힘) */

function makeText(tagName, className, text) {
  const element = document.createElement(tagName);
  element.className = className;
  element.textContent = text;
  return element;
}

function makeIcon(name, className = "") {
  const icon = document.createElement("i");
  icon.className = `bi bi-${name}${className ? ` ${className}` : ""}`;
  icon.setAttribute("aria-hidden", "true");
  return icon;
}

/* 아이콘 + 글자 버튼. label 이 빈 문자열이면 아이콘만 있는 버튼이 되고 title · aria-label 을 붙입니다. */
function makeButton(className, icon, label, title = "") {
  const button = document.createElement("button");
  button.type = "button";
  button.className = className;
  if (icon) button.append(makeIcon(icon));
  if (label) {
    button.append(makeText("span", "", label));
  } else if (title) {
    button.setAttribute("aria-label", title);
  }
  if (title) button.title = title;
  return button;
}

function youtubeIdFromUrl(url) {
  if (!url) return null;
  try {
    const parsed = new URL(url.trim());
    const host = parsed.hostname.replace(/^www\.|^m\.|^music\./, "");
    let id = null;
    if (host === "youtu.be") {
      id = parsed.pathname.slice(1).split("/")[0];
    } else if (host === "youtube.com" || host === "youtube-nocookie.com") {
      id = parsed.searchParams.get("v");
      if (!id) {
        const match = parsed.pathname.match(/^\/(?:shorts|embed|live|v)\/([^/?#]+)/);
        id = match ? match[1] : null;
      }
    }
    return id && /^[A-Za-z0-9_-]{11}$/.test(id) ? id : null;
  } catch {
    return null;
  }
}

function coverHue(text) {
  let hash = 0;
  for (const char of text || "") {
    hash = (hash * 31 + char.codePointAt(0)) >>> 0;
  }
  return hash % 360;
}

/* 제목마다 늘 같은 두 가지 색 (--c1 · --c2) */
function setCoverColors(element, title) {
  const hue = coverHue(title);
  element.style.setProperty("--c1", `hsl(${hue} 78% 62%)`);
  element.style.setProperty("--c2", `hsl(${(hue + 55) % 360} 68% 38%)`);
}

/* 앨범 그림: 제목으로 만든 색 그라데이션 위에, YouTube 썸네일이 있으면 덮어씁니다. */
function paintCover(element, title, videoId = null) {
  setCoverColors(element, title);
  element.dataset.initial = (title || "♪").trim().charAt(0).toUpperCase() || "♪";
  element.replaceChildren();
  if (!videoId) return;
  const image = new Image();
  image.alt = "";
  image.loading = "lazy";
  image.decoding = "async";
  image.referrerPolicy = "no-referrer";
  image.src = `https://i.ytimg.com/vi/${encodeURIComponent(videoId)}/mqdefault.jpg`;
  // 없는 영상은 120px 짜리 회색 기본 그림이 오므로 지우고 색 그림을 보여 줍니다.
  image.addEventListener("load", () => {
    if (image.naturalWidth <= 120) image.remove();
  });
  image.addEventListener("error", () => image.remove());
  element.append(image);
}

function makeCover(title, videoId = null, size = "") {
  const cover = document.createElement("span");
  cover.className = `cover${size ? ` cover-${size}` : ""}`;
  cover.setAttribute("aria-hidden", "true");
  paintCover(cover, title, videoId);
  return cover;
}

function makeAvatar(name) {
  const avatar = makeText("span", "avatar", (name || "?").trim().charAt(0) || "?");
  avatar.setAttribute("aria-hidden", "true");
  avatar.style.setProperty("--c1", `hsl(${coverHue(name)} 70% 55%)`);
  return avatar;
}

function makeStatus(label, tone) {
  return makeText("span", `status-pill ${tone}`, label);
}

function makeEmpty(icon, message) {
  const empty = document.createElement("div");
  empty.className = "empty-state";
  empty.append(makeIcon(icon), makeText("p", "mb-0", message));
  return empty;
}

function formatTime(seconds) {
  const safe = Math.max(0, Math.floor(seconds || 0));
  return `${Math.floor(safe / 60)}:${String(safe % 60).padStart(2, "0")}`;
}
