const form = document.querySelector("#loginForm");
const error = document.querySelector("#loginError");
const submit = form.querySelector("button");
const ssoBtn = document.querySelector("#ssoLoginBtn");
const ssoHint = document.querySelector("#ssoLoginHint");

// SAL Suite SSO Status & Fehlermeldungen prüfen (Button ist immer sichtbar!)
const ssoErr = new URLSearchParams(location.search).get("sso_error");
if (ssoErr) {
  const map = {
    not_configured: "SAL Suite SSO ist noch nicht konfiguriert. Bitte im Admin CP unter 'SAL Music & SSO' (oder per SAL_MUSIC_SSO_SECRET) aktivieren.",
    invalid: "Ungültiger SSO-Anmeldeversuch.",
    expired: "Die SSO-Anmeldung ist abgelaufen. Bitte erneut versuchen.",
    state: "SSO-Sitzung abgelaufen. Bitte erneut anmelden.",
    sub: "Ungültige SAL-Konto-ID.",
  };
  error.textContent = map[ssoErr] || "SAL Suite SSO Anmeldung fehlgeschlagen.";
}
fetch("/api/site/sso-status").then((r) => r.ok ? r.json() : null).then((d) => {
  if (d && !d.sso_enabled && ssoHint) {
    ssoHint.textContent = "Hinweis: Für SAL SSO muss SAL_MUSIC_SSO_SECRET (oder Admin CP → SAL Music & SSO) hinterlegt sein.";
    ssoHint.hidden = false;
  }
}).catch(() => {});
fetch("/api/site/local-ca.crt", { method: "HEAD" }).then((r) => {
  const link = document.querySelector("#localCaDownload");
  if (r.ok && link) link.hidden = false;
}).catch(() => {});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  error.textContent = "";
  submit.disabled = true;
  const body = JSON.stringify(Object.fromEntries(new FormData(form)));
  try {
    const response = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Music-Request": "1" },
      body,
    });
    if (response.ok) {
      location.replace("/");
      return;
    }
    const result = await response.json();
    error.textContent = typeof result.detail === "string" ? result.detail : "Anmeldung fehlgeschlagen.";
  } catch {
    error.textContent = "Verbindung zum Music Generator fehlgeschlagen.";
  } finally {
    form.elements.password.value = "";
    submit.disabled = false;
  }
});
