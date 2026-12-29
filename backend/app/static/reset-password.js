const form = document.querySelector("#reset-form");
const message = document.querySelector("#reset-alert");
const submit = form.querySelector("button");

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  message.classList.add("d-none");
  submit.disabled = true;
  try {
    const password = document.querySelector("#new-password").value;
    if (password !== document.querySelector("#confirm-password").value) {
      document.querySelector("#confirm-password").focus();
      throw new Error("새 비밀번호가 서로 다릅니다.");
    }
    const response = await fetch("/api/auth/reset-password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        email: document.querySelector("#reset-email").value.trim(),
        code: document.querySelector("#reset-code").value.trim(),
        new_password: password,
      }),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || result.status !== "password_reset") {
      throw new Error(result.detail || "비밀번호를 바꾸지 못했습니다. 잠시 후 다시 시도해 주세요.");
    }
    form.reset();
    form.hidden = true;
    document.querySelector("#reset-help").textContent = "비밀번호가 변경됐습니다. 새 비밀번호로 로그인해 주세요.";
    const login = document.querySelector("#back-to-login");
    login.className = "btn btn-primary btn-lg w-100";
    login.textContent = "로그인하기";
    login.focus();
  } catch (error) {
    message.textContent = error instanceof TypeError ? "서버에 연결하지 못했습니다." : error.message;
    message.classList.remove("d-none");
  } finally {
    submit.disabled = false;
  }
});
