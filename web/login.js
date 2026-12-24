const form = document.querySelector("#login"), problem = document.querySelector("#problem"), button = form.querySelector("button");
let first = false;  // no password exists yet

async function call(path, json) {
  const response = await fetch(path, json && { method: "POST", headers: { "X-Studio": "1", "Content-Type": "application/json" }, body: JSON.stringify(json) });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  const { password, repeat } = form.elements;
  problem.textContent = "";
  if (first && password.value !== repeat.value) { problem.textContent = "The two passwords are different."; return; }
  button.disabled = true;
  try {
    await call(first ? "/api/session/create" : "/api/session", { password: password.value });
    location.reload();  // the same address now shows the panel, on the page that was asked for
  } catch (error) {
    problem.textContent = error.message;
    button.disabled = false;
    password.select();
  }
});

call("/api/session").then(({ password_exists }) => {
  first = !password_exists;
  if (first) {
    document.querySelector("h1").textContent = button.textContent = "Create the admin password";
    document.querySelector("#about").hidden = document.querySelector("#repeat").hidden = false;
    form.elements.repeat.required = true;
    form.elements.password.minLength = 8;
    form.elements.password.autocomplete = "new-password";
  }
}).catch(error => { problem.textContent = error.message; }).finally(() => {
  form.hidden = false;
  form.elements.password.focus();
});
