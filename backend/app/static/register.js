const form = document.querySelector("#registration-form");
const alertBox = document.querySelector("#registration-alert");
const submitButton = document.querySelector("#registration-button");

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  alertBox.className = "alert d-none";

  if (form.password.value !== form.confirm_password.value) {
    alertBox.textContent = "비밀번호가 서로 다릅니다.";
    alertBox.className = "alert alert-danger";
    return;
  }

  submitButton.disabled = true;
  try {
    const response = await fetch("/api/auth/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: form.name.value,
        email: form.email.value,
        password: form.password.value,
      }),
    });
    const payload = await response.json();
    if (!response.ok) {
      const detail = Array.isArray(payload.detail)
        ? payload.detail.map((item) => item.msg).join(" ")
        : payload.detail;
      throw new Error(detail || "가입 신청에 실패했습니다.");
    }

    form.reset();
    form.hidden = true;
    alertBox.textContent = payload.message;
    alertBox.className = "alert alert-success";
  } catch (error) {
    alertBox.textContent = error.message;
    alertBox.className = "alert alert-danger";
  } finally {
    submitButton.disabled = false;
  }
});
