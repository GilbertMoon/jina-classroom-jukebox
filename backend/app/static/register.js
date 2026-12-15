const form = document.querySelector("#register-form");
const alertBox = document.querySelector("#register-alert");
const button = document.querySelector("#register-button");

const fieldLabels = { name: "이름", email: "이메일", password: "비밀번호" };

// FastAPI 검증 오류(detail 배열)도 사람이 읽을 수 있는 문장으로 바꿉니다.
function errorMessage(payload, fallback) {
  const detail = payload?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length) {
    return detail
      .map((item) => {
        const field = Array.isArray(item?.loc) ? item.loc[item.loc.length - 1] : null;
        const label = fieldLabels[field];
        if (item?.type === "string_too_short" && label) {
          return `${label}은(는) ${item.ctx?.min_length}자 이상 입력해 주세요.`;
        }
        if (item?.type === "string_too_long" && label) {
          return `${label}은(는) ${item.ctx?.max_length}자 이하로 입력해 주세요.`;
        }
        if (field === "email") return "올바른 이메일 주소를 입력해 주세요.";
        const message = item?.msg || JSON.stringify(item);
        return label ? `${label}: ${message}` : message;
      })
      .join(" ");
  }
  return fallback;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!form.reportValidity()) return;
  button.disabled = true;
  alertBox.className = "alert d-none";
  try {
    const response = await fetch("/api/auth/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: document.querySelector("#name").value,
        email: document.querySelector("#email").value,
        password: document.querySelector("#password").value,
      }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(errorMessage(payload, "가입 신청에 실패했습니다."));
    alertBox.textContent = payload.message;
    alertBox.className = "alert alert-success";
    form.reset();
  } catch (error) {
    alertBox.textContent = error.message;
    alertBox.className = "alert alert-danger";
  } finally {
    button.disabled = false;
  }
});
