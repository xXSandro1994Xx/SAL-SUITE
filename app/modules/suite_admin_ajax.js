(() => {
  const showToast = (message, failed = false) => {
    let box = document.getElementById("sal-admin-toast");
    if (!box) {
      box = document.createElement("div");
      box.id = "sal-admin-toast";
      box.setAttribute("role", "status");
      box.setAttribute("aria-live", "polite");
      document.body.appendChild(box);
    }
    box.textContent = (failed ? "⚠️ " : "✅ ") + message;
    box.dataset.state = failed ? "error" : "ok";
    box.classList.add("visible");
    clearTimeout(box._timer);
    box._timer = setTimeout(() => box.classList.remove("visible"), 3400);
  };

  const getFormButtons = (form) => {
    const btns = [...form.querySelectorAll("button")];
    if (form.id) {
      btns.push(...document.querySelectorAll(`button[form="${CSS.escape(form.id)}"]`));
    }
    return btns;
  };

  const getStatusNode = (form) => {
    if (form.id) {
      const linked = document.querySelector(`[data-admin-status-for="${CSS.escape(form.id)}"]`);
      if (linked) return linked;
    }
    return (
      form.querySelector("[data-admin-status]") ||
      form.closest("tr")?.querySelector("[data-admin-status]") ||
      null
    );
  };

  const report = (form, message, failed = false) => {
    const node = getStatusNode(form);
    if (node) {
      node.textContent = message;
      node.dataset.failed = failed ? "true" : "false";
    }
  };

  const parseResponsePayload = async (response) => {
    const ct = (response.headers.get("content-type") || "").toLowerCase();
    if (ct.includes("application/json")) {
      try {
        return await response.json();
      } catch (_) {
        return null;
      }
    }
    return null;
  };

  const refreshContainer = async (target) => {
    if (!target || !target.id) return;
    const activeSearch = {};
    document.querySelectorAll("[data-admin-search], [data-admin-role-filter]").forEach((el) => {
      if (el.id) activeSearch[el.id] = el.value;
    });
    const res = await fetch(location.href, {
      credentials: "same-origin",
      headers: { "Cache-Control": "no-cache" },
    });
    if (!res.ok) throw new Error("Ansicht konnte nicht aktualisiert werden.");
    const doc = new DOMParser().parseFromString(await res.text(), "text/html");
    const next = doc.getElementById(target.id);
    if (!next) return;
    target.replaceWith(next);
    Object.entries(activeSearch).forEach(([id, val]) => {
      const el = document.getElementById(id);
      if (el) {
        el.value = val;
        el.dispatchEvent(new Event("input", { bubbles: true }));
        el.dispatchEvent(new Event("change", { bubbles: true }));
      }
    });
    document.dispatchEvent(new CustomEvent("sal:admin-refreshed", { detail: { element: next } }));
  };

  const applyTableFilters = (tableId) => {
    const tbody = document.getElementById(tableId);
    if (!tbody) return;
    const searchInput = document.querySelector(`[data-admin-search="${CSS.escape(tableId)}"]`);
    const roleSelect = document.querySelector(`[data-admin-role-filter="${CSS.escape(tableId)}"]`);
    const query = (searchInput?.value || "").trim().toLocaleLowerCase();
    const role = (roleSelect?.value || "").trim().toLocaleLowerCase();

    let visible = 0;
    tbody.querySelectorAll("tr[data-filter-row]").forEach((row) => {
      const hayParts = [row.textContent || ""];
      row.querySelectorAll("input[type=text], input[type=search], input[type=email], input:not([type])").forEach((inp) => {
        if (inp.value) hayParts.push(inp.value);
      });
      const hay = hayParts.join(" ").toLocaleLowerCase();
      const rowRole = (row.dataset.role || "").toLocaleLowerCase();
      const matchQuery = !query || hay.includes(query);
      const matchRole = !role || rowRole === role;
      const show = matchQuery && matchRole;
      row.hidden = !show;
      if (show) visible += 1;
    });

    const counter = document.querySelector(`[data-filter-count="${CSS.escape(tableId)}"]`);
    if (counter) counter.textContent = String(visible);
  };

  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (event.defaultPrevented || !form.matches("form[data-admin-ajax]")) return;
    event.preventDefault();

    const confirmMsg = form.getAttribute("data-confirm");
    if (confirmMsg && !window.confirm(confirmMsg)) return;

    const formData = new FormData(form);
    if (event.submitter?.name) {
      formData.append(event.submitter.name, event.submitter.value);
    }

    const buttons = getFormButtons(form);
    buttons.forEach((btn) => { btn.disabled = true; });
    report(form, "Speichern …", false);

    try {
      const response = await fetch(form.action, {
        method: (form.method || "POST").toUpperCase(),
        body: formData,
        credentials: "same-origin",
        redirect: "manual",
        headers: {
          "X-Requested-With": "XMLHttpRequest",
          Accept: "application/json",
        },
      });

      const payload = await parseResponsePayload(response);
      if (response.type !== "opaqueredirect" && !response.ok) {
        const msg =
          payload?.detail ||
          payload?.message ||
          `Aktion fehlgeschlagen (HTTP ${response.status}).`;
        throw new Error(msg);
      }
      if (payload && payload.ok === false) {
        throw new Error(payload.detail || payload.message || "Aktion fehlgeschlagen.");
      }

      const okMsg = payload?.message || form.getAttribute("data-success-msg") || "Gespeichert";
      if (form.hasAttribute("data-admin-reset")) form.reset();
      const dialog = form.closest("dialog");
      if (dialog && dialog.open) dialog.close();

      const refreshTarget =
        (form.dataset.refreshTarget && document.getElementById(form.dataset.refreshTarget)) ||
        form.closest("[data-admin-refresh]") ||
        document.querySelector("[data-admin-refresh]");

      if (refreshTarget && !form.hasAttribute("data-no-refresh")) {
        await refreshContainer(refreshTarget);
      } else {
        buttons.forEach((btn) => { btn.disabled = false; });
        report(form, "✓ " + okMsg, false);
      }
      showToast(okMsg, false);
    } catch (error) {
      buttons.forEach((btn) => { btn.disabled = false; });
      const msg = error?.message || "Speichern fehlgeschlagen.";
      report(form, msg, true);
      showToast(msg, true);
    }
  });

  document.addEventListener("input", (event) => {
    const target = event.target;
    if (target.dataset?.adminSearch) {
      applyTableFilters(target.dataset.adminSearch);
    }
  });

  document.addEventListener("change", (event) => {
    const target = event.target;
    if (target.dataset?.adminRoleFilter) {
      applyTableFilters(target.dataset.adminRoleFilter);
    }
    const row = target.closest("tr[data-filter-row]");
    if (row && target.matches("input, select")) {
      row.classList.add("row-dirty");
      const status = row.querySelector("[data-admin-status]");
      if (status && !status.textContent.includes("Ungespeichert")) {
        status.textContent = "● Ungespeichert";
        status.dataset.failed = "false";
      }
    }
  });

  document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-dialog-open]");
    if (opener) {
      const dlg = document.getElementById(opener.dataset.dialogOpen);
      if (dlg && typeof dlg.showModal === "function") {
        dlg.showModal();
        const firstInput = dlg.querySelector("input:not([type=hidden]), select, textarea");
        if (firstInput) firstInput.focus();
      }
      return;
    }
    const closer = event.target.closest("[data-dialog-close]");
    if (closer) {
      closer.closest("dialog")?.close();
      return;
    }
    if (event.target.tagName === "DIALOG" && event.target.classList.contains("sal-modal")) {
      const rect = event.target.getBoundingClientRect();
      const inside =
        event.clientX >= rect.left &&
        event.clientX <= rect.right &&
        event.clientY >= rect.top &&
        event.clientY <= rect.bottom;
      if (!inside) event.target.close();
    }
  });
})();
