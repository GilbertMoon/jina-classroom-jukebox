const form = document.querySelector("#login-form");
const alertBox = document.querySelector("#login-alert");
const submitButton = document.querySelector("#login-button");

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  alertBox.classList.add("d-none");
  submitButton.disabled = true;

  try {
    const response = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        email: form.email.value,
        password: form.password.value,
      }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail =
        typeof payload?.detail === "string" && payload.detail.trim()
          ? payload.detail
          : Array.isArray(payload?.detail) && payload.detail.length
            ? payload.detail.map((item) => item?.msg || JSON.stringify(item)).join(", ")
            : "로그인에 실패했습니다.";
      throw new Error(detail);
    }
    window.location.assign(payload.user.role === "ADMIN" ? "/admin" : "/student");
  } catch (error) {
    alertBox.textContent = error.message;
    alertBox.classList.remove("d-none");
  } finally {
    submitButton.disabled = false;
  }
});
