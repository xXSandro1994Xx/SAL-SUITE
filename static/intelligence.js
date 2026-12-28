/* ================================================================
   SAL AI Intelligence Suite – KI Chat, Langzeitgedächtnis & Coding KI
   ================================================================ */
(() => {
  const chatView = $("#chatView");
  const codingView = $("#codingView");
  if (!chatView || !codingView) return;

  let curChatId = null;
  let curCodingId = null;
  let curCodingProjId = null;
  let curCodingFile = "";
  let curCodingDir = "";
  let workingCodingProjId = null;
  let codingProjectsCache = [];
  const codingTreeCache = new Map();
  const expandedCodingProjects = new Set();
  const expandedCodingFolders = new Set();
  let pendingUploadTarget = { pid: null, dir: "" };
  let showArchived = false;
  let pendingAtts = [];
  let activeAbort = null;

  // ---- Simple Safe Markdown Renderer (Code blocks, Tables, Headings, Bold/Italic, Lists) ----
  function renderMd(raw) {
    let s = esc(raw || "");
    const codeBlocks = [];
    s = s.replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
      const idx = codeBlocks.length;
      codeBlocks.push(
        `<div class="ai-code-wrap"><div class="ai-code-head"><span>${lang || "code"}</span><button type="button" class="sek mini ai-copy-code">Kopieren</button></div><pre><code>${code}</code></pre></div>`,
      );
      return `@@CODE_${idx}@@`;
    });
    // Markdown tables
    s = s.replace(/((?:^\|.+\|\s*$\n?){2,})/gm, (block) => {
      const rows = block.trim().split("\n").map((r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim()));
      if (rows.length < 2) return block;
      const bodyRows = rows.filter((_, i) => i !== 1);
      const head = `<tr>${bodyRows[0].map((c) => `<th>${c}</th>`).join("")}</tr>`;
      const body = bodyRows.slice(1).map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("");
      return `<table class="ai-table"><thead>${head}</thead><tbody>${body}</tbody></table>`;
    });
    s = s.replace(/^### (.+)$/gm, "<h4>$1</h4>");
    s = s.replace(/^## (.+)$/gm, "<h3>$1</h3>");
    s = s.replace(/^# (.+)$/gm, "<h2>$1</h2>");
    s = s.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/\*(.+?)\*/g, "<em>$1</em>");
    s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
    s = s.replace(/^- (.+)$/gm, "<li>$1</li>");
    s = s.replace(/(<li>[\s\S]*?<\/li>)/g, "<ul>$1</ul>").replace(/<\/ul>\s*<ul>/g, "");
    s = s.replace(/\n/g, "<br>");
    s = s.replace(/@@CODE_(\d+)@@/g, (_, i) => codeBlocks[Number(i)] || "");
    return s;
  }

  // ---- LLM Status & Settings Dialog ----
  async function loadLlmStatus() {
    try {
      const data = await api("/api/llm/status");
      const b = data.backends || {};
      const sel = $("#chatModelSelect");
      if (sel) {
        const prev = sel.value;
        const opts = [new Option("✨ Automatisch (AI Router)", "auto")];
        const seen = new Set(["auto"]);
        for (const m of [...(b.embedded?.models || []), ...(b.ollama?.models || []), ...(b.llamacpp?.models || []), ...(b.openai_compat?.models || [])]) {
          if (!seen.has(m)) { seen.add(m); opts.push(new Option(m, m)); }
        }
        sel.replaceChildren(...opts);
        if (seen.has(prev)) sel.value = prev;
      }

      const emb = b.embedded || {};
      const stEl = $("#llmBackendsStatus");
      if (stEl) {
        stEl.innerHTML = [
          `Direkt integriert (GGUF): <strong>${emb.ok ? `Aktiv (${emb.models.length} Modell(e))` : "Noch kein Modell geladen"}</strong>`,
          `Ollama: <strong>${b.ollama?.ok ? `Verbunden (${b.ollama.models.length})` : "Aus"}</strong>`,
          `llama.cpp: <strong>${b.llamacpp?.ok ? "Verbunden" : "Aus"}</strong>`,
        ].join(" · ");
      }

      const instSt = $("#llmEmbeddedInstallStatus");
      const inst = emb.install || {};
      if (instSt) {
        if (inst.running) {
          instSt.textContent = `⏳ ${inst.progress}`;
          setTimeout(loadLlmStatus, 2500);
        } else if (inst.error) {
          instSt.textContent = `❌ Fehler: ${inst.error}`;
        } else if (inst.done && inst.progress) {
          instSt.textContent = inst.progress;
        } else {
          instSt.textContent = "Kein Ollama oder externer Server nötig — die KI läuft direkt in SAL AI und gibt nach jeder Antwort 100 % VRAM wieder frei.";
        }
      }

      const f = $("#llmSettingsForm");
      if (f && data.settings) {
        for (const [k, v] of Object.entries(data.settings)) {
          const el = f.elements[k];
          if (!el) continue;
          if (el.type === "checkbox") el.checked = Boolean(v);
          else if (v !== null && v !== undefined) el.value = v;
        }
      }

      const cat = $("#llmCatalogList");
      if (cat && b.embedded_catalog) {
        cat.replaceChildren(...b.embedded_catalog.map((m) => {
          const row = document.createElement("div");
          row.className = "daw-hist-item";
          row.innerHTML = `<div class="daw-hist-info"><strong>${esc(m.name)} (${m.size_gb} GB · ${esc(m.license)})</strong><span>${esc(m.rtx3080_note)}</span></div>`;
          const btns = document.createElement("div");
          btns.className = "daw-hist-btns";
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = m.installed ? "sek mini" : "aktion mini";
          btn.textContent = m.installed ? "✓ Direkt integriert" : (inst.running && inst.model_id === m.id ? "⏳ Lädt …" : "⬇ Direkt installieren");
          btn.disabled = m.installed || Boolean(inst.running);
          btn.onclick = async () => {
            btn.disabled = true; btn.textContent = "⏳ Startet …";
            try {
              await api("/api/llm/embedded/install", { method: "POST", body: JSON.stringify({ model: m.id }) });
              loadLlmStatus();
            } catch (err) { alert(err.message); btn.disabled = false; btn.textContent = "⬇ Direkt installieren"; }
          };
          btns.append(btn);
          if (m.installed) {
            const del = document.createElement("button");
            del.type = "button"; del.className = "sek mini danger"; del.textContent = "Entfernen";
            del.onclick = async () => {
              if (!confirm(`${m.name} entfernen?`)) return;
              await api(`/api/llm/embedded/${encodeURIComponent(m.id)}`, { method: "DELETE" });
              loadLlmStatus();
            };
            btns.append(del);
          }
          row.append(btns);
          return row;
        }));
      }
    } catch { /* ignore */ }
  }

  $("#llmSettingsForm")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = ev.currentTarget;
    await api("/api/llm/settings", {
      method: "PUT",
      body: JSON.stringify({
        provider: f.elements.provider.value,
        ollama_url: f.elements.ollama_url.value,
        llamacpp_url: f.elements.llamacpp_url.value,
        openai_base_url: f.elements.openai_base_url.value,
        default_chat_model: f.elements.default_chat_model.value,
        default_coding_model: f.elements.default_coding_model.value,
        default_vision_model: f.elements.default_vision_model.value,
        context_size: Number(f.elements.context_size.value),
        gpu_layers: Number(f.elements.gpu_layers.value),
        kv_cache_quant: f.elements.kv_cache_quant.value,
        memory_enabled: f.elements.memory_enabled.checked,
        auto_memory_extract: f.elements.auto_memory_extract.checked,
      }),
    });
    loadLlmStatus();
    $("#llmSettingsDlg").close();
  });

  $("#chatLlmSettingsBtn")?.addEventListener("click", () => { loadLlmStatus(); $("#llmSettingsDlg").showModal(); });
  $("#navSettings")?.addEventListener("click", () => { loadLlmStatus(); $("#llmSettingsDlg").showModal(); });

  // ---- Long-Term Memory Dialog ----
  async function loadMemories() {
    const list = await api("/api/memory");
    const wrap = $("#aiMemoryList");
    if (!list.length) { wrap.innerHTML = '<p class="small">Noch keine Erinnerungen gespeichert.</p>'; return; }
    wrap.replaceChildren(...list.map((m) => {
      const row = document.createElement("div");
      row.className = "daw-hist-item";
      row.innerHTML = `<div class="daw-hist-info"><strong>${esc(m.content)}</strong><span>Kategorie: ${esc(m.category)} · Wichtigkeit ${m.importance}/10</span></div>`;
      const del = document.createElement("button");
      del.type = "button"; del.className = "sek mini danger"; del.textContent = "Löschen";
      del.onclick = async () => { await api(`/api/memory/${encodeURIComponent(m.id)}`, { method: "DELETE" }); loadMemories(); };
      row.append(del);
      return row;
    }));
  }
  $("#chatMemoryBtn")?.addEventListener("click", () => { loadMemories(); $("#aiMemoryDlg").showModal(); });
  $("#aiMemoryForm")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = ev.currentTarget;
    await api("/api/memory", { method: "POST", body: JSON.stringify({ content: f.elements.content.value, category: f.elements.category.value, importance: 8 }) });
    f.reset();
    loadMemories();
  });

  // ---- Chat Folders & Conversations ----
  async function loadChatFolders() {
    const list = await api("/api/chat/folders");
    const sel = $("#chatFolderFilter");
    const prev = sel.value;
    sel.replaceChildren(new Option("Alle Ordner", ""), ...list.map((f) => new Option(`📁 ${f.name}`, f.id)));
    if (list.some((f) => f.id === prev)) sel.value = prev;
  }

  $("#chatNewFolderBtn")?.addEventListener("click", async () => {
    const name = prompt("Name für den Chat-Ordner:")?.trim();
    if (!name) return;
    await api("/api/chat/folders", { method: "POST", body: JSON.stringify({ name }) });
    loadChatFolders();
  });

  async function loadConversations(mode = "chat") {
    const q = mode === "chat" ? ($("#chatSearchInput")?.value || "") : "";
    const fid = mode === "chat" ? ($("#chatFolderFilter")?.value || "") : "";
    const arch = mode === "chat" ? showArchived : false;
    const list = await api(`/api/chat/conversations?mode=${mode}&archived=${arch}&q=${encodeURIComponent(q)}&folder_id=${encodeURIComponent(fid)}`);

    if (mode === "coding") return;

    const wrap = $("#chatConvList");
    if (!list.length) { wrap.innerHTML = '<p class="small" style="padding:8px">Keine Chats gefunden.</p>'; return; }
    wrap.replaceChildren(...list.map((c) => {
      const row = document.createElement("div");
      row.className = "ai-conv-item" + (c.id === curChatId ? " active" : "");
      const btn = document.createElement("button");
      btn.type = "button"; btn.className = "ai-conv-open";
      btn.textContent = `${c.pinned ? "📌 " : ""}${c.title}`;
      btn.onclick = () => openConversation(c.id, "chat");
      const acts = document.createElement("div");
      acts.className = "ai-conv-acts";
      const pin = document.createElement("button");
      pin.type = "button"; pin.title = "Anpinnen"; pin.textContent = "📌";
      pin.onclick = async () => { await api(`/api/chat/conversations/${c.id}`, { method: "PATCH", body: JSON.stringify({ pinned: !c.pinned }) }); loadConversations("chat"); };
      const ren = document.createElement("button");
      ren.type = "button"; ren.title = "Umbenennen"; ren.textContent = "✏️";
      ren.onclick = async () => {
        const t = prompt("Neuer Chat-Titel:", c.title)?.trim();
        if (t) { await api(`/api/chat/conversations/${c.id}`, { method: "PATCH", body: JSON.stringify({ title: t }) }); loadConversations("chat"); }
      };
      const arc = document.createElement("button");
      arc.type = "button"; arc.title = c.archived ? "Wiederherstellen" : "Archivieren"; arc.textContent = "📦";
      arc.onclick = async () => { await api(`/api/chat/conversations/${c.id}`, { method: "PATCH", body: JSON.stringify({ archived: !c.archived }) }); loadConversations("chat"); };
      const del = document.createElement("button");
      del.type = "button"; del.title = "Löschen"; del.textContent = "✕";
      del.onclick = async () => {
        if (!confirm(`Chat „${c.title}“ löschen?`)) return;
        await api(`/api/chat/conversations/${c.id}`, { method: "DELETE" });
        if (curChatId === c.id) { curChatId = null; $("#chatMessages").innerHTML = ""; }
        loadConversations("chat");
      };
      acts.append(pin, ren, arc, del);
      row.append(btn, acts);
      return row;
    }));
  }

  function renderMessageNode(m, mode) {
    const art = document.createElement("article");
    art.className = `ai-msg ai-msg-${m.role}`;
    const metaHtml = m.role === "assistant" && (m.tool_used || m.model_used)
      ? `<div class="ai-msg-meta"><span class="daw-badge ai">${esc(m.tool_used || m.model_used)}</span></div>` : "";
    const attHtml = (m.attachments || []).length
      ? `<div class="ai-msg-atts">${m.attachments.map((a) => a.kind === "image"
          ? `<img src="${a.url}" alt="${esc(a.filename)}" class="ai-att-img">`
          : `<a class="sek mini" href="${a.url}" download>📎 ${esc(a.filename)}</a>`).join("")}</div>` : "";
    const mediaHtml = (m.media || []).length
      ? `<div class="ai-msg-media">${m.media.map((md) => md.kind === "image"
          ? `<div class="ai-gen-media"><img src="${md.url}" alt="${esc(md.title)}"><div class="vs-insp-btns"><a class="download mini" download href="${md.url}">Herunterladen</a></div></div>`
          : `<div class="daw-badge">⚡ Auftrag ${esc(md.job_id || "")} eingereiht</div>`).join("")}</div>` : "";
    const actionsHtml = m.role === "assistant"
      ? `<div class="ai-msg-actions"><button type="button" class="sek mini ai-copy-msg">Kopieren</button><button type="button" class="sek mini ai-regen-msg">↻ Neu generieren</button></div>`
      : `<div class="ai-msg-actions"><button type="button" class="sek mini ai-edit-msg">✏️ Bearbeiten</button></div>`;

    art.innerHTML = `${metaHtml}${attHtml}<div class="ai-msg-body">${renderMd(m.content)}</div>${mediaHtml}${actionsHtml}`;
    art.dataset.rawContent = m.content || "";
    art.dataset.mode = mode;
    return art;
  }

  async function openConversation(cid, mode = "chat") {
    const conv = await api(`/api/chat/conversations/${encodeURIComponent(cid)}`);
    if (mode === "coding") {
      curCodingId = conv.id;
      const box = $("#codingMessages");
      box.replaceChildren(...(conv.messages || []).map((m) => renderMessageNode(m, "coding")));
      box.scrollTop = box.scrollHeight;
    } else {
      curChatId = conv.id;
      $("#chatActiveTitle").textContent = conv.title;
      const box = $("#chatMessages");
      box.replaceChildren(...(conv.messages || []).map((m) => renderMessageNode(m, "chat")));
      box.scrollTop = box.scrollHeight;
      loadConversations("chat");
    }
  }

  // ---- Attachments (Upload + Drag & Drop) ----
  function renderPendingAtts() {
    const bar = $("#chatPendingAtts");
    bar.hidden = !pendingAtts.length;
    bar.replaceChildren(...pendingAtts.map((a, idx) => {
      const chip = document.createElement("span");
      chip.className = "daw-badge";
      chip.innerHTML = `📎 ${esc(a.filename)} <button type="button" style="border:0;background:none;padding:0 2px;cursor:pointer">✕</button>`;
      chip.querySelector("button").onclick = () => { pendingAtts.splice(idx, 1); renderPendingAtts(); };
      return chip;
    }));
  }

  async function uploadFiles(fileList) {
    for (const f of fileList) {
      const fd = new FormData();
      fd.append("file", f);
      if (curChatId) fd.append("conversation_id", curChatId);
      const saved = await api("/api/chat/attachments", { method: "POST", body: fd });
      pendingAtts.push(saved);
    }
    renderPendingAtts();
  }

  $("#chatFileInput")?.addEventListener("change", (ev) => {
    if (ev.target.files?.length) uploadFiles(ev.target.files).catch((e) => alert(e.message));
    ev.target.value = "";
  });
  const dz = $("#chatDropZone");
  dz?.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("drag"); });
  dz?.addEventListener("dragleave", () => dz.classList.remove("drag"));
  dz?.addEventListener("drop", (e) => {
    e.preventDefault(); dz.classList.remove("drag");
    if (e.dataTransfer?.files?.length) uploadFiles(e.dataTransfer.files).catch((err) => alert(err.message));
  });

  // ---- Streaming Send (Chat & Coding) ----
  async function sendStreamingMessage(mode, text, regenerate = false) {
    const isCode = mode === "coding";
    const box = $(isCode ? "#codingMessages" : "#chatMessages");
    const stopBtn = $(isCode ? "#codingStopBtn" : "#chatStopBtn");
    const sendBtn = $(isCode ? "#codingSendBtn" : "#chatSendBtn");

    let cid = isCode ? curCodingId : curChatId;
    if (!cid) {
      if (isCode) {
        const proj = await api("/api/coding/projects", { method: "POST", body: JSON.stringify({ name: text.slice(0, 42) || "Neues Projekt" }) });
        curCodingProjId = proj.id;
        cid = proj.conversation_id;
        curCodingId = cid;
        $("#codingActiveProjTitle").textContent = `📁 ${proj.name}`;
        $("#codingMessages").innerHTML = "";
        loadCodingProjects();
      } else {
        const created = await api("/api/chat/conversations", {
          method: "POST",
          body: JSON.stringify({ title: text.slice(0, 56), mode, folder_id: $("#chatFolderFilter")?.value || null }),
        });
        cid = created.id;
        curChatId = cid;
        $("#chatActiveTitle").textContent = created.title;
        box.innerHTML = "";
      }
    }

    let fullPrompt = text;
    if (isCode && !curCodingFile) {
      const scratch = $("#codingScratchpad")?.value?.trim();
      if (scratch) fullPrompt += `\n\n\`\`\`\n${scratch}\n\`\`\``;
    }

    const attIds = isCode ? [] : pendingAtts.map((a) => a.id);
    if (!regenerate) {
      box.append(renderMessageNode({ role: "user", content: fullPrompt, attachments: isCode ? [] : [...pendingAtts] }, mode));
    }
    if (!isCode) { pendingAtts = []; renderPendingAtts(); }

    const assistantNode = renderMessageNode({ role: "assistant", content: "" }, mode);
    const bodyEl = assistantNode.querySelector(".ai-msg-body");
    // Aufklappbare ChatGPT-ähnliche "Denkt nach / Prozess"-Code-Box direkt über der Antwort
    const thinkDetails = document.createElement("details");
    thinkDetails.className = "ai-think-box thinking";
    thinkDetails.innerHTML = `<summary><span class="ai-think-dot"></span><span class="ai-think-label">Denkt nach …</span></summary><pre class="ai-think-log"></pre>`;
    bodyEl.before(thinkDetails);
    const thinkLabel = thinkDetails.querySelector(".ai-think-label");
    const thinkLog = thinkDetails.querySelector(".ai-think-log");
    const tStart = performance.now();
    const logLines = [];
    const appendThinkLog = (line) => {
      const sec = ((performance.now() - tStart) / 1000).toFixed(1);
      logLines.push(`[${sec}s] ${line}`);
      if (thinkLog) {
        thinkLog.textContent = logLines.join("\n");
        thinkLog.scrollTop = thinkLog.scrollHeight;
      }
    };
    appendThinkLog(`Anfrage gestartet (${isCode ? "Coding KI" : "KI Chat"}) · Modell: ${isCode ? "auto" : ($("#chatModelSelect")?.value || "auto")}`);
    const thinkTimer = setInterval(() => {
      const sec = Math.floor((performance.now() - tStart) / 1000);
      if (thinkLabel && thinkDetails.classList.contains("thinking")) {
        thinkLabel.textContent = `Denkt nach … (${sec}s)`;
      }
    }, 500);

    box.append(assistantNode);
    box.scrollTop = box.scrollHeight;

    activeAbort = new AbortController();
    stopBtn.hidden = false;
    sendBtn.disabled = true;
    if (isCode && curCodingProjId) {
      workingCodingProjId = curCodingProjId;
      $("#codingWorkStatus").textContent = "⏳ Coding KI arbeitet …";
      loadCodingProjects();
    }

    let rawAcc = "";
    let cleanAcc = "";
    let thinkAcc = "";
    try {
      const resp = await fetch(`/api/chat/conversations/${encodeURIComponent(cid)}/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Music-Request": "1" },
        body: JSON.stringify({
          content: fullPrompt,
          attachment_ids: attIds,
          model_id: isCode ? "auto" : ($("#chatModelSelect")?.value || "auto"),
          regenerate,
          coding_project_id: isCode ? curCodingProjId : null,
          active_file: isCode ? curCodingFile : "",
        }),
        signal: activeAbort.signal,
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const reader = resp.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        const parts = buf.split("\n\n");
        buf = parts.pop() || "";
        for (const chunk of parts) {
          if (!chunk.startsWith("data:")) continue;
          const ev = JSON.parse(chunk.slice(5).trim());
          if (ev.type === "meta" && ev.route) {
            $(isCode ? "#codingModelBadge" : "#chatRouteBadge").textContent = `✨ ${ev.route.label}`;
            appendThinkLog(`AI Router → ${ev.route.label} (${ev.route.intent || "chat"})`);
          } else if (ev.type === "status" && ev.text) {
            appendThinkLog(ev.text);
          } else if (ev.type === "delta") {
            rawAcc += ev.text;
            // Eventuelle <think>...</think> Blöcke (Qwen3 / DeepSeek) live in die Prozess-Code-Box umleiten!
            const thinkMatch = rawAcc.match(/<think>([\s\S]*?)(<\/think>|$)/i);
            if (thinkMatch) {
              thinkAcc = thinkMatch[1].trim();
              if (thinkLog) {
                thinkLog.textContent = logLines.join("\n") + (thinkAcc ? "\n\n--- Gedankengang ---\n" + thinkAcc : "");
                thinkLog.scrollTop = thinkLog.scrollHeight;
              }
            }
            cleanAcc = rawAcc.replace(/<think>[\s\S]*?(<\/think>|$)/gi, "").trim();
            bodyEl.innerHTML = cleanAcc ? renderMd(cleanAcc) : `<span class="small" style="opacity:0.65">Antwort wird formuliert …</span>`;
            assistantNode.dataset.rawContent = cleanAcc;
            box.scrollTop = box.scrollHeight;
          } else if (ev.type === "media" && ev.media?.length) {
            appendThinkLog(`Medien-Ausgabe erzeugt (${ev.media.length} Element(e))`);
            const mWrap = document.createElement("div");
            mWrap.className = "ai-msg-media";
            mWrap.innerHTML = ev.media.map((md) => md.kind === "image"
              ? `<div class="ai-gen-media"><img src="${md.url}" alt="${esc(md.title)}"><div class="vs-insp-btns"><a class="download mini" download href="${md.url}">Herunterladen</a></div></div>`
              : `<div class="daw-badge">⚡ Auftrag ${esc(md.job_id || "")} eingereiht</div>`).join("");
            bodyEl.after(mWrap);
          } else if (ev.type === "error") {
            appendThinkLog(`FEHLER: ${ev.detail}`);
            bodyEl.innerHTML = `<p style="color:var(--error)">${esc(ev.detail)}</p>`;
          }
        }
      }
      const totalSec = ((performance.now() - tStart) / 1000).toFixed(1);
      appendThinkLog(`Fertiggestellt (${cleanAcc.length} Zeichen in ${totalSec}s).`);
      thinkDetails.classList.remove("thinking");
      if (thinkLabel) thinkLabel.textContent = `Gedankengang & Prozess (${totalSec}s) · Aufklappen`;
      loadConversations(mode);
    } catch (err) {
      appendThinkLog(`Abgebrochen: ${err.message}`);
      thinkDetails.classList.remove("thinking");
      if (thinkLabel) thinkLabel.textContent = "Prozess (abgebrochen)";
      if (err.name !== "AbortError") bodyEl.innerHTML = `<p style="color:var(--error)">${esc(err.message)}</p>`;
    } finally {
      clearInterval(thinkTimer);
      activeAbort = null;
      stopBtn.hidden = true;
      sendBtn.disabled = false;
      if (isCode) {
        workingCodingProjId = null;
        $("#codingWorkStatus").textContent = "";
        loadCodingProjects();
      }
    }
  }

  // ---- Event Wiring ----
  $("#chatInputForm")?.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const inp = $("#chatPromptInput");
    const txt = inp.value.trim();
    if (!txt) return;
    inp.value = "";
    sendStreamingMessage("chat", txt, false);
  });
  $("#chatPromptInput")?.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); $("#chatInputForm").requestSubmit(); }
  });
  $("#chatStopBtn")?.addEventListener("click", () => activeAbort?.abort());

  // ---- Coding Projects (Collapsible Tree, Subfolders, Folder/File Drag & Drop, ZIP Import/Export) ----
  function updateCodingTargetBar() {
    const bar = $("#codingTargetBar");
    if (!bar) return;
    const proj = codingProjectsCache.find((p) => p.id === curCodingProjId);
    const label = proj ? `${proj.name}/${curCodingDir ? curCodingDir + "/" : ""}` : "/";
    bar.innerHTML = `Zielordner: <code>${esc(label)}</code> · Dateien oder ganze Ordner links auf Unterordner oder hierher ziehen`;
  }

  function buildTreeStructure(files, dirs) {
    const root = { folders: new Map(), files: [] };
    const ensureDir = (dirPath) => {
      if (!dirPath) return root;
      let node = root;
      for (const seg of dirPath.split("/").filter(Boolean)) {
        if (!node.folders.has(seg)) node.folders.set(seg, { folders: new Map(), files: [] });
        node = node.folders.get(seg);
      }
      return node;
    };
    for (const d of (dirs || [])) ensureDir(d);
    for (const f of (files || [])) {
      const parts = f.path.split("/").filter(Boolean);
      const name = parts.pop();
      const parent = ensureDir(parts.join("/"));
      parent.files.push({ name, path: f.path, size: f.size });
    }
    return root;
  }

  async function extractDroppedItems(dataTransfer) {
    const out = [];
    const items = dataTransfer?.items ? [...dataTransfer.items] : [];
    const entries = items
      .map((it) => (typeof it.webkitGetAsEntry === "function" ? it.webkitGetAsEntry() : null))
      .filter(Boolean);
    if (!entries.length) {
      for (const f of (dataTransfer?.files || [])) {
        out.push({ file: f, relPath: f.webkitRelativePath || f.name });
      }
      return out;
    }
    async function walk(entry, prefix) {
      if (entry.isFile) {
        const file = await new Promise((res, rej) => entry.file(res, rej));
        out.push({ file, relPath: prefix ? `${prefix}/${entry.name}` : entry.name });
      } else if (entry.isDirectory) {
        const reader = entry.createReader();
        const nextPrefix = prefix ? `${prefix}/${entry.name}` : entry.name;
        while (true) {
          const batch = await new Promise((res, rej) => reader.readEntries(res, rej));
          if (!batch.length) break;
          for (const child of batch) await walk(child, nextPrefix);
        }
      }
    }
    for (const entry of entries) {
      await walk(entry, "");
    }
    return out;
  }

  function attachDropHandlers(el, pid, targetDir) {
    el.addEventListener("dragover", (e) => {
      e.preventDefault();
      e.stopPropagation();
      el.classList.add("drag-over");
    });
    el.addEventListener("dragleave", (e) => {
      e.stopPropagation();
      el.classList.remove("drag-over");
    });
    el.addEventListener("drop", async (e) => {
      e.preventDefault();
      e.stopPropagation();
      el.classList.remove("drag-over");
      const dropped = await extractDroppedItems(e.dataTransfer);
      if (dropped.length) await uploadCodingItems(dropped, pid, targetDir);
    });
  }

  function expandPathParents(pid, dirPath) {
    expandedCodingProjects.add(pid);
    if (!dirPath) return;
    const segs = dirPath.split("/").filter(Boolean);
    let acc = "";
    for (const s of segs) {
      acc = acc ? `${acc}/${s}` : s;
      expandedCodingFolders.add(`${pid}:${acc}`);
    }
  }

  async function refreshProjectTreeData(pid) {
    if (!pid) return { files: [], dirs: [] };
    const data = await api(`/api/coding/projects/${encodeURIComponent(pid)}/files`);
    const tree = { files: data.files || [], dirs: data.dirs || [] };
    codingTreeCache.set(pid, tree);
    return tree;
  }

  async function openCodingFile(pid, filePath) {
    const proj = codingProjectsCache.find((p) => p.id === pid);
    if (proj && curCodingProjId !== pid) {
      await selectCodingProject(proj, true);
    }
    const res = await api(`/api/coding/projects/${encodeURIComponent(pid)}/file?path=${encodeURIComponent(filePath)}`);
    curCodingFile = filePath;
    const parts = filePath.split("/");
    parts.pop();
    curCodingDir = parts.join("/");
    $("#codingActiveFileLabel").textContent = `📄 ${filePath}`;
    $("#codingScratchpad").value = res.content || "";
    $("#codingSaveFileBtn").disabled = false;
    updateCodingTargetBar();
    renderCodingProjectTree();
  }

  async function createCodingSubfolder(pid, parentDir) {
    const label = parentDir ? `Unterordner in „${parentDir}“ anlegen:` : "Name für den neuen Unterordner (z. B. src oder src/utils):";
    const raw = prompt(label)?.trim().replace(/^\/+|\/+$/g, "");
    if (!raw) return;
    const fullPath = parentDir ? `${parentDir}/${raw}` : raw;
    const res = await api(`/api/coding/projects/${encodeURIComponent(pid)}/folder`, {
      method: "POST",
      body: JSON.stringify({ path: fullPath }),
    });
    codingTreeCache.set(pid, { files: res.files || [], dirs: res.dirs || [] });
    expandPathParents(pid, res.path || fullPath);
    curCodingDir = res.path || fullPath;
    updateCodingTargetBar();
    renderCodingProjectTree();
  }

  function renderTreeBranch(pid, node, parentPath) {
    const branch = document.createElement("div");
    branch.className = "ai-tree-children";

    const folderNames = [...node.folders.keys()].sort((a, b) => a.localeCompare(b));
    for (const fname of folderNames) {
      const folderPath = parentPath ? `${parentPath}/${fname}` : fname;
      const key = `${pid}:${folderPath}`;
      const isOpen = expandedCodingFolders.has(key);
      const isTarget = curCodingProjId === pid && curCodingDir === folderPath;

      const wrap = document.createElement("div");
      const row = document.createElement("div");
      row.className = "ai-tree-row ai-tree-folder" + (isTarget ? " target-dir" : "");
      attachDropHandlers(row, pid, folderPath);

      const tog = document.createElement("button");
      tog.type = "button";
      tog.className = "ai-tree-toggle";
      tog.textContent = isOpen ? "▼" : "▶";
      tog.title = isOpen ? "Zuklappen" : "Aufklappen";
      tog.onclick = () => {
        if (expandedCodingFolders.has(key)) expandedCodingFolders.delete(key);
        else expandedCodingFolders.add(key);
        renderCodingProjectTree();
      };

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ai-tree-name";
      btn.textContent = `${isOpen ? "📂" : "📁"} ${fname}`;
      btn.title = `${folderPath} (Klicken zum Auswählen/Aufklappen · Dateien/Ordner direkt hierher ziehen)`;
      btn.onclick = async () => {
        const proj = codingProjectsCache.find((p) => p.id === pid);
        if (proj && curCodingProjId !== pid) await selectCodingProject(proj, true);
        curCodingDir = folderPath;
        if (expandedCodingFolders.has(key)) expandedCodingFolders.delete(key);
        else expandedCodingFolders.add(key);
        updateCodingTargetBar();
        renderCodingProjectTree();
      };

      const acts = document.createElement("span");
      acts.className = "ai-tree-actions";

      const upFileBtn = document.createElement("button");
      upFileBtn.type = "button";
      upFileBtn.className = "ai-tree-act";
      upFileBtn.title = `Dateien direkt in „${folderPath}“ hochladen`;
      upFileBtn.textContent = "↑";
      upFileBtn.onclick = (e) => {
        e.stopPropagation();
        pendingUploadTarget = { pid, dir: folderPath };
        $("#codingTargetFileInput").click();
      };

      const upDirBtn = document.createElement("button");
      upDirBtn.type = "button";
      upDirBtn.className = "ai-tree-act";
      upDirBtn.title = `Unterordner samt Dateien direkt in „${folderPath}“ hochladen`;
      upDirBtn.textContent = "📂";
      upDirBtn.onclick = (e) => {
        e.stopPropagation();
        pendingUploadTarget = { pid, dir: folderPath };
        $("#codingTargetFolderInput").click();
      };

      const addSubBtn = document.createElement("button");
      addSubBtn.type = "button";
      addSubBtn.className = "ai-tree-act";
      addSubBtn.title = `Neuen Unterordner in „${folderPath}“ erstellen`;
      addSubBtn.textContent = "＋";
      addSubBtn.onclick = (e) => {
        e.stopPropagation();
        createCodingSubfolder(pid, folderPath);
      };

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "ai-tree-act";
      delBtn.title = `Unterordner „${folderPath}“ inkl. Inhalt löschen`;
      delBtn.textContent = "✕";
      delBtn.onclick = async (e) => {
        e.stopPropagation();
        if (!confirm(`Unterordner „${folderPath}“ inklusive aller enthaltenen Dateien löschen?`)) return;
        const res = await api(`/api/coding/projects/${encodeURIComponent(pid)}/folder?path=${encodeURIComponent(folderPath)}`, { method: "DELETE" });
        codingTreeCache.set(pid, { files: res.files || [], dirs: res.dirs || [] });
        if (curCodingDir === folderPath || curCodingDir.startsWith(folderPath + "/")) curCodingDir = "";
        if (curCodingFile.startsWith(folderPath + "/")) {
          curCodingFile = "";
          $("#codingScratchpad").value = "";
          $("#codingSaveFileBtn").disabled = true;
          $("#codingActiveFileLabel").textContent = "📄 Code-Editor";
        }
        updateCodingTargetBar();
        loadCodingProjects();
      };

      acts.append(upFileBtn, upDirBtn, addSubBtn, delBtn);
      row.append(tog, btn, acts);
      wrap.append(row);

      if (isOpen) {
        wrap.append(renderTreeBranch(pid, node.folders.get(fname), folderPath));
      }
      branch.append(wrap);
    }

    const sortedFiles = [...node.files].sort((a, b) => a.name.localeCompare(b.name));
    for (const f of sortedFiles) {
      const row = document.createElement("div");
      row.className = "ai-tree-row ai-tree-file" + (curCodingProjId === pid && curCodingFile === f.path ? " active" : "");
      attachDropHandlers(row, pid, parentPath);

      const spacer = document.createElement("span");
      spacer.className = "ai-tree-toggle";
      spacer.textContent = "·";

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ai-tree-name";
      btn.textContent = `📄 ${f.name}`;
      btn.title = f.path;
      btn.onclick = () => openCodingFile(pid, f.path);

      const acts = document.createElement("span");
      acts.className = "ai-tree-actions";
      const del = document.createElement("button");
      del.type = "button";
      del.className = "ai-tree-act";
      del.title = `Datei „${f.path}“ löschen`;
      del.textContent = "✕";
      del.onclick = async (e) => {
        e.stopPropagation();
        if (!confirm(`Datei „${f.path}“ löschen?`)) return;
        const res = await api(`/api/coding/projects/${encodeURIComponent(pid)}/file?path=${encodeURIComponent(f.path)}`, { method: "DELETE" });
        codingTreeCache.set(pid, { files: res.files || [], dirs: res.dirs || [] });
        if (curCodingFile === f.path) {
          curCodingFile = "";
          $("#codingScratchpad").value = "";
          $("#codingSaveFileBtn").disabled = true;
          $("#codingActiveFileLabel").textContent = "📄 Code-Editor";
        }
        loadCodingProjects();
      };
      acts.append(del);
      row.append(spacer, btn, acts);
      branch.append(row);
    }

    if (!folderNames.length && !sortedFiles.length) {
      const empty = document.createElement("div");
      empty.className = "small";
      empty.style.cssText = "padding:3px 8px;opacity:0.7";
      empty.textContent = "Leer — Dateien oder Ordner hierher ziehen";
      branch.append(empty);
    }
    return branch;
  }

  function renderCodingProjectTree() {
    const wrap = $("#codingProjectList");
    if (!codingProjectsCache.length) {
      wrap.innerHTML = '<p class="small" style="padding:8px">Noch kein Projektordner. Klicke auf „＋ Neuer Projektordner“.</p>';
      $("#codingZipExportBtn").hidden = true;
      updateCodingTargetBar();
      return;
    }
    wrap.replaceChildren(...codingProjectsCache.map((p) => {
      const projBox = document.createElement("div");
      projBox.className = "ai-tree-proj";
      const isOpen = expandedCodingProjects.has(p.id);
      const isCur = p.id === curCodingProjId;

      const row = document.createElement("div");
      row.className = "ai-tree-row" + (isCur ? " active" : "");
      attachDropHandlers(row, p.id, "");

      const tog = document.createElement("button");
      tog.type = "button";
      tog.className = "ai-tree-toggle";
      tog.textContent = isOpen ? "▼" : "▶";
      tog.title = isOpen ? "Projektbaum zuklappen" : "Projektbaum aufklappen";
      tog.onclick = async () => {
        if (expandedCodingProjects.has(p.id)) {
          expandedCodingProjects.delete(p.id);
        } else {
          expandedCodingProjects.add(p.id);
          await refreshProjectTreeData(p.id);
        }
        renderCodingProjectTree();
      };

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ai-tree-name";
      btn.textContent = `${isOpen ? "📂" : "📁"} ${p.name} (${p.file_count})`;
      btn.title = `${p.name} — Klicken zum Öffnen · Dateien/Ordner direkt hierher ziehen`;
      btn.onclick = () => selectCodingProject(p);

      row.append(tog, btn);

      if (workingCodingProjId === p.id) {
        const spin = document.createElement("span");
        spin.className = "ai-proj-working";
        spin.innerHTML = '<span class="daw-spinner"></span> arbeitet';
        row.append(spin);
      }

      const acts = document.createElement("span");
      acts.className = "ai-tree-actions";

      const upBtn = document.createElement("button");
      upBtn.type = "button";
      upBtn.className = "ai-tree-act";
      upBtn.title = "Dateien in Projekt-Hauptordner hochladen";
      upBtn.textContent = "↑";
      upBtn.onclick = (e) => {
        e.stopPropagation();
        pendingUploadTarget = { pid: p.id, dir: "" };
        $("#codingTargetFileInput").click();
      };

      const addSubBtn = document.createElement("button");
      addSubBtn.type = "button";
      addSubBtn.className = "ai-tree-act";
      addSubBtn.title = "Neuen Unterordner im Projekt anlegen";
      addSubBtn.textContent = "＋";
      addSubBtn.onclick = (e) => {
        e.stopPropagation();
        createCodingSubfolder(p.id, "");
      };

      const del = document.createElement("button");
      del.type = "button";
      del.className = "ai-tree-act";
      del.title = "Projektordner löschen";
      del.textContent = "✕";
      del.onclick = async (e) => {
        e.stopPropagation();
        if (!confirm(`Projektordner „${p.name}“ inkl. Dateien & Chat löschen?`)) return;
        await api(`/api/coding/projects/${encodeURIComponent(p.id)}`, { method: "DELETE" });
        codingTreeCache.delete(p.id);
        expandedCodingProjects.delete(p.id);
        if (curCodingProjId === p.id) {
          curCodingProjId = null; curCodingId = null; curCodingFile = ""; curCodingDir = "";
          $("#codingMessages").innerHTML = "";
          $("#codingScratchpad").value = "";
          $("#codingActiveFileLabel").textContent = "📄 Code-Editor";
        }
        loadCodingProjects();
      };
      acts.append(upBtn, addSubBtn, del);
      row.append(acts);
      projBox.append(row);

      if (isOpen) {
        const cached = codingTreeCache.get(p.id) || { files: [], dirs: [] };
        const tree = buildTreeStructure(cached.files, cached.dirs);
        projBox.append(renderTreeBranch(p.id, tree, ""));
      }
      return projBox;
    }));
    updateCodingTargetBar();
  }

  async function loadCodingProjects() {
    try {
      codingProjectsCache = await api("/api/coding/projects");
      if (!curCodingProjId && codingProjectsCache.length) {
        await selectCodingProject(codingProjectsCache[0]);
        return;
      }
      if (curCodingProjId) {
        expandedCodingProjects.add(curCodingProjId);
        await refreshProjectTreeData(curCodingProjId);
      }
      renderCodingProjectTree();
    } catch { /* ignore */ }
  }

  async function selectCodingProject(proj, keepDir = false) {
    curCodingProjId = proj.id;
    curCodingId = proj.conversation_id;
    curCodingFile = "";
    if (!keepDir) curCodingDir = "";
    expandedCodingProjects.add(proj.id);
    $("#codingActiveProjTitle").textContent = `📁 ${proj.name}`;
    $("#codingActiveFileLabel").textContent = "📄 Code-Editor";
    $("#codingSaveFileBtn").disabled = true;
    $("#codingScratchpad").value = "";
    const expBtn = $("#codingZipExportBtn");
    expBtn.hidden = false;
    expBtn.href = `/api/coding/projects/${encodeURIComponent(proj.id)}/export-zip`;
    await openConversation(proj.conversation_id, "coding");
    await refreshProjectTreeData(proj.id);
    renderCodingProjectTree();
  }

  async function uploadCodingItems(items, pid = curCodingProjId, targetDir = curCodingDir) {
    if (!pid) { alert("Bitte zuerst links einen Projektordner anlegen oder auswählen."); return; }
    const BATCH_SIZE = 40;
    const targetLabel = targetDir ? ` → ${targetDir}/` : "";
    let totalAdded = 0;
    let lastRes = null;
    try {
      for (let offset = 0; offset < items.length; offset += BATCH_SIZE) {
        const chunk = items.slice(offset, offset + BATCH_SIZE);
        const fd = new FormData();
        fd.append("target_dir", targetDir || "");
        for (const it of chunk) {
          const f = it.file || it;
          const rel = it.relPath || f.webkitRelativePath || f.name;
          fd.append("files", f, f.name);
          fd.append("paths", rel);
        }
        const doneCount = Math.min(offset + chunk.length, items.length);
        $("#codingWorkStatus").textContent = `⏳ Lade ${doneCount}/${items.length} Datei(en)${targetLabel} …`;
        lastRes = await api(`/api/coding/projects/${encodeURIComponent(pid)}/upload`, { method: "POST", body: fd });
        totalAdded += Number(lastRes.added || 0);
      }
      if (lastRes) codingTreeCache.set(pid, { files: lastRes.files || [], dirs: lastRes.dirs || [] });
      expandPathParents(pid, targetDir);
      $("#codingWorkStatus").textContent = `✅ ${totalAdded} Datei(en) importiert${targetLabel}`;
      setTimeout(() => { $("#codingWorkStatus").textContent = ""; }, 3000);
      await loadCodingProjects();
    } catch (err) {
      alert(err.message);
      $("#codingWorkStatus").textContent = "";
    }
  }

  $("#codingNewProjBtn")?.addEventListener("click", async () => {
    const name = prompt("Name für den neuen Projektordner:")?.trim();
    if (!name) return;
    const proj = await api("/api/coding/projects", { method: "POST", body: JSON.stringify({ name }) });
    codingProjectsCache = [proj, ...codingProjectsCache];
    await selectCodingProject(proj);
  });
  $("#codingNewSubfolderBtn")?.addEventListener("click", () => {
    if (!curCodingProjId) { alert("Bitte zuerst einen Projektordner anlegen oder auswählen."); return; }
    createCodingSubfolder(curCodingProjId, curCodingDir);
  });
  $("#codingZipImportInput")?.addEventListener("change", (ev) => {
    if (ev.target.files?.length) uploadCodingItems([...ev.target.files], curCodingProjId, curCodingDir);
    ev.target.value = "";
  });
  $("#codingFolderUploadInput")?.addEventListener("change", (ev) => {
    if (ev.target.files?.length) {
      const items = [...ev.target.files].map((f) => ({ file: f, relPath: f.webkitRelativePath || f.name }));
      uploadCodingItems(items, curCodingProjId, curCodingDir);
    }
    ev.target.value = "";
  });
  $("#codingFileUploadInput")?.addEventListener("change", (ev) => {
    if (ev.target.files?.length) uploadCodingItems([...ev.target.files], curCodingProjId, curCodingDir);
    ev.target.value = "";
  });
  $("#codingTargetFileInput")?.addEventListener("change", (ev) => {
    if (ev.target.files?.length && pendingUploadTarget.pid) {
      uploadCodingItems([...ev.target.files], pendingUploadTarget.pid, pendingUploadTarget.dir);
    }
    ev.target.value = "";
  });
  $("#codingTargetFolderInput")?.addEventListener("change", (ev) => {
    if (ev.target.files?.length && pendingUploadTarget.pid) {
      const items = [...ev.target.files].map((f) => ({ file: f, relPath: f.webkitRelativePath || f.name }));
      uploadCodingItems(items, pendingUploadTarget.pid, pendingUploadTarget.dir);
    }
    ev.target.value = "";
  });
  const cDz = $("#codingFilesDropZone");
  cDz?.addEventListener("dragover", (e) => { e.preventDefault(); cDz.classList.add("drag"); });
  cDz?.addEventListener("dragleave", () => cDz.classList.remove("drag"));
  cDz?.addEventListener("drop", async (e) => {
    e.preventDefault(); cDz.classList.remove("drag");
    const dropped = await extractDroppedItems(e.dataTransfer);
    if (dropped.length) await uploadCodingItems(dropped, curCodingProjId, curCodingDir);
  });
  $("#codingNewFileBtn")?.addEventListener("click", async () => {
    if (!curCodingProjId) { alert("Bitte zuerst einen Projektordner anlegen."); return; }
    const defPrefix = curCodingDir ? `${curCodingDir}/` : "";
    const path = prompt("Dateiname (inkl. optionalem Unterordner):", defPrefix)?.trim();
    if (!path || path.endsWith("/")) return;
    const res = await api(`/api/coding/projects/${encodeURIComponent(curCodingProjId)}/file`, {
      method: "PUT",
      body: JSON.stringify({ path, content: "" }),
    });
    codingTreeCache.set(curCodingProjId, { files: res.files || [], dirs: res.dirs || [] });
    curCodingFile = path;
    const parts = path.split("/");
    parts.pop();
    curCodingDir = parts.join("/");
    expandPathParents(curCodingProjId, curCodingDir);
    $("#codingActiveFileLabel").textContent = `📄 ${path}`;
    $("#codingScratchpad").value = "";
    $("#codingSaveFileBtn").disabled = false;
    updateCodingTargetBar();
    loadCodingProjects();
  });
  $("#codingSaveFileBtn")?.addEventListener("click", async () => {
    if (!curCodingProjId || !curCodingFile) return;
    const res = await api(`/api/coding/projects/${encodeURIComponent(curCodingProjId)}/file`, {
      method: "PUT",
      body: JSON.stringify({ path: curCodingFile, content: $("#codingScratchpad").value }),
    });
    codingTreeCache.set(curCodingProjId, { files: res.files || [], dirs: res.dirs || [] });
    $("#codingWorkStatus").textContent = `💾 ${curCodingFile} gespeichert`;
    setTimeout(() => { $("#codingWorkStatus").textContent = ""; }, 2000);
    renderCodingProjectTree();
  });

  $("#codingForm")?.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const inp = $("#codingInput");
    const txt = inp.value.trim();
    if (!txt) return;
    inp.value = "";
    sendStreamingMessage("coding", txt, false);
  });
  $("#codingStopBtn")?.addEventListener("click", () => activeAbort?.abort());

  $("#chatNewBtn")?.addEventListener("click", () => { curChatId = null; $("#chatActiveTitle").textContent = "Neuer Chat"; $("#chatMessages").innerHTML = ""; });
  $("#chatSearchInput")?.addEventListener("input", () => loadConversations("chat"));
  $("#chatFolderFilter")?.addEventListener("change", () => loadConversations("chat"));
  $("#chatToggleArchBtn")?.addEventListener("click", (ev) => {
    showArchived = !showArchived;
    ev.currentTarget.setAttribute("aria-pressed", String(showArchived));
    loadConversations("chat");
  });

  // Quick prompts, copy, edit, regenerate
  document.addEventListener("click", (ev) => {
    const qp = ev.target.closest("[data-chat-prompt]");
    if (qp) { $("#chatPromptInput").value = qp.dataset.chatPrompt; $("#chatInputForm").requestSubmit(); return; }
    const cp = ev.target.closest("[data-code-preset]");
    if (cp) { $("#codingInput").value = cp.dataset.codePreset; $("#codingForm").requestSubmit(); return; }
    const copyCode = ev.target.closest(".ai-copy-code");
    if (copyCode) {
      const code = copyCode.closest(".ai-code-wrap")?.querySelector("code")?.textContent || "";
      navigator.clipboard?.writeText(code).catch(() => {});
      copyCode.textContent = "Kopiert!"; setTimeout(() => { copyCode.textContent = "Kopieren"; }, 1200);
      return;
    }
    const copyMsg = ev.target.closest(".ai-copy-msg");
    if (copyMsg) {
      const txt = copyMsg.closest(".ai-msg")?.dataset.rawContent || "";
      navigator.clipboard?.writeText(txt).catch(() => {});
      copyMsg.textContent = "Kopiert!"; setTimeout(() => { copyMsg.textContent = "Kopieren"; }, 1200);
      return;
    }
    const editMsg = ev.target.closest(".ai-edit-msg");
    if (editMsg) {
      const msg = editMsg.closest(".ai-msg");
      const target = msg?.dataset.mode === "coding" ? $("#codingInput") : $("#chatPromptInput");
      if (target) { target.value = msg.dataset.rawContent || ""; target.focus(); }
      return;
    }
    const regen = ev.target.closest(".ai-regen-msg");
    if (regen) {
      const msg = regen.closest(".ai-msg");
      const mode = msg?.dataset.mode || "chat";
      const prevUser = [...msg.parentElement.querySelectorAll(".ai-msg-user")].pop();
      if (prevUser) sendStreamingMessage(mode, prevUser.dataset.rawContent || "", true);
    }
  });

  window.onIntelligenceShown = (mode) => {
    loadLlmStatus();
    if (mode === "chat") { loadChatFolders(); loadConversations("chat"); }
    if (mode === "coding") { loadCodingProjects(); }
  };

  // Initial load if KI Chat is the default view
  if (!chatView.hidden) window.onIntelligenceShown("chat");
})();
