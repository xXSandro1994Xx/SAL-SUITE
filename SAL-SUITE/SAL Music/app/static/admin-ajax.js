(() => {
  const errorText = async (response) => {
    try {
      const data = await response.json();
      if (typeof data.detail === "string") return data.detail;
    } catch (error) {}
    return `Speichern fehlgeschlagen (HTTP ${response.status}).`;
  };

  const report = (form, message, failed) => {
    const output = form.querySelector("[data-admin-status]") || form.closest("tr")?.querySelector("[data-admin-status]");
    if (output) {
      output.textContent = message;
      output.dataset.failed = failed ? "true" : "false";
    } else if (failed) {
      alert(message);
    }
  };

  const replaceFrom = (html, target) => {
    const next = new DOMParser().parseFromString(html, "text/html").getElementById(target.id);
    if (!next) throw new Error("Bereich nicht gefunden.");
    next.hidden = target.hidden;
    target.replaceWith(next);
    document.dispatchEvent(new CustomEvent("admin:refreshed", { detail: { element: next } }));
  };

  const refresh = async (target) => {
    if (!target?.id) return;
    const response = await fetch(location.href, { credentials: "same-origin" });
    if (!response.ok) throw new Error("Aktualisierung fehlgeschlagen.");
    replaceFrom(await response.text(), target);
  };

  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (event.defaultPrevented || !form.matches("form[data-admin-ajax]")) return;
    event.preventDefault();
    const data = new FormData(form);
    if (event.submitter?.name) data.append(event.submitter.name, event.submitter.value);
    const buttons = [...form.querySelectorAll("button")];
    if (form.id) buttons.push(...document.querySelectorAll(`button[form="${form.id}"]`));
    buttons.forEach((button) => { button.disabled = true; });
    report(form, "Speichern …", false);
    try {
      const response = await fetch(form.action, { method: "POST", body: data, credentials: "same-origin", redirect: "manual" });
      if (!response.ok && response.type !== "opaqueredirect") throw new Error(await errorText(response));
      if (form.hasAttribute("data-admin-reset")) form.reset();
      form.closest("dialog")?.close();
      await refresh(form.closest("[data-admin-refresh]"));
    } catch (error) {
      buttons.forEach((button) => { button.disabled = false; });
      report(form, error.message || "Speichern fehlgeschlagen.", true);
    }
  });

  const applyFilter = async (form) => {
    const target = document.getElementById(form.dataset.adminFilter);
    if (!target) return;
    const params = new URLSearchParams(new FormData(form));
    const url = `${form.action}?${params}`;
    try {
      const response = await fetch(url, { credentials: "same-origin" });
      if (!response.ok) throw new Error();
      replaceFrom(await response.text(), target);
      history.replaceState(null, "", url);
    } catch (error) {
      if (error.name !== "AbortError") alert("Suche fehlgeschlagen. Bitte erneut versuchen.");
    }
  };

  let filterTimer;
  document.addEventListener("input", (event) => {
    const target = event.target;
    if (target.dataset.adminSearch) {
      const query = target.value.toLocaleLowerCase();
      document.getElementById(target.dataset.adminSearch)?.querySelectorAll("tbody tr").forEach((row) => {
        row.hidden = !row.textContent.toLocaleLowerCase().includes(query);
      });
      return;
    }
    const form = target.closest("form[data-admin-filter]");
    if (form && target.matches("input:not([type=checkbox]):not([type=hidden])")) {
      clearTimeout(filterTimer);
      filterTimer = setTimeout(() => applyFilter(form), 300);
    }
  });

  document.addEventListener("change", (event) => {
    const form = event.target.closest("form[data-admin-filter]");
    if (form && event.target.matches("select")) applyFilter(form);
  });

  document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-dialog-open]");
    if (opener) {
      document.getElementById(opener.dataset.dialogOpen)?.showModal();
      return;
    }
    event.target.closest("[data-dialog-close]")?.closest("dialog")?.close();
  });
})();
