const profileMenu = $("#profileMenu");
const profileDialog = $("#profileDlg");
const profileForm = $("#profileForm");
let account;

function showProfile(profile, fresh = false) {
  const name = profile.display_name || profile.username;
  $("#profileName").textContent = profile.display_name ? `${name} (@${profile.username})` : `@${profile.username}`;
  $("#profileBio").textContent = profile.bio;
  $("#profileInitials").textContent = [...name].slice(0, 2).join("").toUpperCase();
  $("#profileInitials").hidden = !!profile.has_avatar;
  for (const image of [$("#profilePicture"), $("#profileMenuAvatar")]) {
    image.hidden = !profile.has_avatar;
    if (profile.has_avatar) {
      if (fresh || !image.getAttribute("src")) image.src = `/api/profile/avatar?v=${Date.now()}`;
    } else {
      image.removeAttribute("src");
    }
  }
}

async function openProfile(editing) {
  profileDialog.showModal();
  $("#profileHeading").textContent = editing ? "Profil bearbeiten" : "Profil anzeigen";
  profileForm.hidden = true;
  $("#profileStatus").textContent = "";
  try {
    const profile = await api("/api/profile");
    showProfile(profile);
    profileForm.reset();
    profileForm.elements.display_name.value = profile.display_name;
    profileForm.elements.bio.value = profile.bio;
    profileForm.hidden = !editing;
  } catch (error) {
    $("#profileStatus").textContent = error.message;
  }
}

$("#viewProfile").onclick = () => {
  if (window.openUserControlPanel) {
    window.openUserControlPanel("melody");
    return;
  }
  openProfile(false);
};
$("#editProfile").onclick = () => {
  if (window.openUserControlPanel) {
    window.openUserControlPanel("profile");
    return;
  }
  openProfile(true);
};
profileForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = profileForm.querySelector("button");
  button.disabled = true;
  try {
    const profile = await api("/api/profile", { method: "PUT", body: new FormData(profileForm) });
    showProfile(profile, true);
    profileForm.elements.avatar.value = "";
    profileForm.elements.remove_avatar.checked = false;
    $("#profileStatus").textContent = "Profil gespeichert.";
  } catch (error) {
    $("#profileStatus").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

document.addEventListener("click", (event) => {
  if (!profileMenu.contains(event.target) || event.target.closest(".profile-menu-actions button")) {
    profileMenu.open = false;
  }
});

$("#personalSettings").onclick = () => {
  $("#personalLayout").value = $(".wrap").classList.contains("side") ? "side" : "stack";
  $("#personalDlg").showModal();
};
$("#personalLayout").onchange = (event) => setLayout(event.target.value);

$("#logoutBtn").onclick = async () => {
  try {
    await api("/api/auth/logout", { method: "POST" });
    location.replace("/login");
  } catch (error) {
    announce(error.message, true);
  }
};

Promise.all([api("/api/auth/me"), api("/api/profile")]).then(([session, profile]) => {
  account = session;
  const isAdm = account.role === "admin";
  $("#usersBtn").hidden = !isAdm;
  const navAdmin = $("#navAdmin");
  if (navAdmin) navAdmin.hidden = !isAdm;
  showProfile(profile);
}).catch((error) => announce(error.message, true));

const adminDialog = $("#usersDlg");
const userForm = $("#userForm");
const usersStatus = $("#usersStatus");
const imageForm = $("#imageAdminForm");
const siteAdminForm = $("#siteAdminForm");
let editingAccount = null;
let userSearchRequest = 0;

function fillUser(user = null) {
  editingAccount = user;
  userForm.reset();
  $("#userFormHeading").textContent = user ? "Benutzer bearbeiten" : "Benutzer anlegen";
  $("#saveUser").textContent = user ? "Änderungen speichern" : "Benutzer anlegen";
  $("#userDisplayField").hidden = !user;
  $("#deleteUser").hidden = !user || user.username === account?.username;
  userForm.elements.password.required = !user;
  $("#userPasswordHint").textContent = user ? "Leer lassen, um das bisherige Passwort zu behalten." : "Mindestens 12 Zeichen.";
  if (user) {
    userForm.elements.username.value = user.username;
    userForm.elements.display_name.value = user.display_name;
    userForm.elements.role.value = user.role;
  }
}

async function loadUsers() {
  const query = ++userSearchRequest;
  const users = await api(`/api/users?q=${encodeURIComponent($("#userSearch").value)}`);
  if (query !== userSearchRequest) return;
  $("#usersList").replaceChildren(...users.map(user => {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "sek";
    const name = user.display_name ? `${user.display_name} (@${user.username})` : user.username;
    button.textContent = user.role === "admin" ? `${name} (Admin)` : name;
    button.onclick = () => { usersStatus.textContent = ""; fillUser(user); userForm.elements.username.focus(); };
    item.append(button);
    return item;
  }));
  if (!users.length) usersStatus.textContent = "Keine passenden Benutzer gefunden.";
}

function showImageSettings(settings) {
  imageForm.reset();
  imageForm.elements.mode.value = settings.mode;
  if (imageForm.elements.hardware_profile && settings.hardware_profile) {
    imageForm.elements.hardware_profile.value = settings.hardware_profile;
  }
  if (imageForm.elements.fp8_enabled) imageForm.elements.fp8_enabled.checked = !!settings.fp8_enabled;
  if (imageForm.elements.fast_disk) imageForm.elements.fast_disk.checked = !!settings.fast_disk;
  if (imageForm.elements.fallback_cover) imageForm.elements.fallback_cover.checked = settings.fallback_cover !== false;
  $("#imageKeyStatus").textContent = [
    settings.has_local ? "Ein lokaler Bilddienst ist eingerichtet." : "Noch kein lokaler Bilddienst eingerichtet.",
    settings.has_key ? "Ein OpenAI-Schlüssel ist gespeichert." :
      settings.has_env_key ? "Ein OpenAI-Schlüssel ist in der Serverumgebung gesetzt." : "Kein OpenAI-Schlüssel eingerichtet.",
    settings.queue ? `Bild-Queue: max. 1 aktiv (${settings.queue.busy ? "läuft" : "frei"}, ${settings.queue.queued} wartend).` : "",
  ].filter(Boolean).join(" ");
}

function showSiteSettings(settings) {
  siteAdminForm.elements.fork_url.value = settings.fork_url || "";
  siteAdminForm.elements.source_url.value = settings.source_url || "";
  siteAdminForm.elements.coffee_url.value = settings.coffee_url || "";
  siteAdminForm.elements.changelog.value = settings.changelog || "";
  siteAdminForm.elements.roadmap.value = settings.roadmap || "";
  siteAdminForm.elements.roadmap_progress.value = settings.roadmap_progress ?? 0;
  updateRoadmapProgress();
  renderRoadmapTasks();
}

function updateRoadmapProgress() {
  $("#roadmapProgressValue").value = `${siteAdminForm.elements.roadmap_progress.value} %`;
}

function renderRoadmapTasks() {
  const lines = siteAdminForm.elements.roadmap.value.split(/\r?\n/);
  const tasks = lines.map((line, lineNumber) => ({ line, lineNumber, match: line.match(/^(\s*-\s+\[)([ xX])(\]\s+)(.+)$/) }))
    .filter((item) => item.match);
  const box = $("#roadmapTasks");
  box.replaceChildren(...tasks.map((task) => {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = task.match[2].toLowerCase() === "x";
    input.onchange = () => {
      lines[task.lineNumber] = `${task.match[1]}${input.checked ? "x" : " "}${task.match[3]}${task.match[4]}`;
      siteAdminForm.elements.roadmap.value = lines.join("\n");
    };
    label.append(input, document.createTextNode(task.match[4]));
    return label;
  }));
  if (!tasks.length) box.textContent = "Noch keine Checkbox-Aufgaben in der ROADMAP.md.";
}

$("#usersBtn").onclick = async () => {
  if (window.switchSalAppView && $("#adminView")) {
    window.switchSalAppView("admin");
    return;
  }
  $("#imageStatus").textContent = "";
  imageForm.reset();
  document.querySelector('[data-admin-target="users"]').click();
  adminDialog.showModal();
  try {
    const [imageSettings, siteSettings] = await Promise.all([
      api("/api/admin/image-settings"), api("/api/admin/site-settings"),
    ]);
    showImageSettings(imageSettings);
    showSiteSettings(siteSettings);
  } catch (error) {
    $("#imageStatus").textContent = error.message;
  }
};

siteAdminForm.onsubmit = async (event) => {
  event.preventDefault();
  const button = siteAdminForm.querySelector("button");
  button.disabled = true;
  $("#siteAdminStatus").textContent = "";
  try {
    const values = Object.fromEntries(new FormData(siteAdminForm));
    showSiteSettings(await api("/api/admin/site-settings", { method: "PUT", body: JSON.stringify(values) }));
    $("#siteAdminStatus").textContent = "Projektinformationen gespeichert. Changelog, Roadmap und Footer werden nach dem Neuladen aktualisiert.";
  } catch (error) {
    $("#siteAdminStatus").textContent = error.message;
  } finally {
    button.disabled = false;
  }
};
siteAdminForm.elements.roadmap.oninput = renderRoadmapTasks;
siteAdminForm.elements.roadmap_progress.oninput = updateRoadmapProgress;

const adminViews = {
  users: [$("#openUserManager").parentElement],
  images: [imageForm.previousElementSibling, imageForm, $("#imageStatus")],
  project: [siteAdminForm.previousElementSibling, siteAdminForm, $("#siteAdminStatus")],
  system: [$("#btnSettings").parentElement],
};
document.querySelectorAll("[data-admin-target]").forEach((button) => {
  button.onclick = () => {
    document.querySelectorAll("[data-admin-target]").forEach((item) => item.classList.toggle("on", item === button));
    for (const [name, elements] of Object.entries(adminViews)) {
      elements.forEach((element) => { element.hidden = name !== button.dataset.adminTarget; });
    }
  };
});
const userManager = $("#userManagerDlg");
$("#openUserManager").onclick = async () => {
  adminDialog.close();
  fillUser();
  $("#userSearch").value = "";
  $("#usersList").replaceChildren();
  usersStatus.textContent = "";
  userManager.showModal();
  try { await loadUsers(); } catch (error) { usersStatus.textContent = error.message; }
};
$("#userManagerBack").onclick = (event) => {
  event.preventDefault();
  userManager.close();
  $("#usersBtn").click();
};
$("#newUser").onclick = () => { fillUser(); userForm.elements.username.focus(); };
$("#userSearchForm").onsubmit = async (event) => {
  event.preventDefault();
  usersStatus.textContent = "";
  try { await loadUsers(); } catch (error) { usersStatus.textContent = error.message; }
};

userForm.onsubmit = async (event) => {
  event.preventDefault();
  const previous = editingAccount;
  const values = Object.fromEntries(new FormData(userForm));
  const button = $("#saveUser");
  button.disabled = true;
  try {
    const path = previous ? `/api/users/${encodeURIComponent(previous.username)}` : "/api/users";
    const updated = await api(path, { method: previous ? "PUT" : "POST", body: JSON.stringify(values) });
    if (previous?.username === account.username && (values.password || updated.username !== previous.username || updated.role !== previous.role)) {
      location.replace("/login");
      return;
    }
    fillUser();
    usersStatus.textContent = `Konto für ${updated.username} gespeichert.`;
    await loadUsers();
  } catch (error) {
    usersStatus.textContent = error.message;
  } finally {
    userForm.elements.password.value = "";
    button.disabled = false;
  }
};

$("#deleteUser").onclick = async () => {
  const user = editingAccount;
  if (!user || !confirm(`Konto „${user.username}“ löschen und alle zugehörigen Freigaben widerrufen?`)) return;
  const button = $("#deleteUser");
  button.disabled = true;
  try {
    await api(`/api/users/${encodeURIComponent(user.username)}`, { method: "DELETE" });
    fillUser();
    usersStatus.textContent = `Konto „${user.username}“ gelöscht.`;
    await loadUsers();
  } catch (error) {
    usersStatus.textContent = error.message;
  } finally {
    button.disabled = false;
  }
};

imageForm.onsubmit = async (event) => {
  event.preventDefault();
  const form = imageForm.elements;
  const button = imageForm.querySelector("button");
  button.disabled = true;
  try {
    const settings = await api("/api/admin/image-settings", { method: "PUT", body: JSON.stringify({
      mode: form.mode.value,
      api_key: form.api_key.value,
      clear_key: form.clear_key.checked,
      hardware_profile: form.hardware_profile?.value || "balanced",
      fp8_enabled: !!form.fp8_enabled?.checked,
      fast_disk: !!form.fast_disk?.checked,
      fallback_cover: !!form.fallback_cover?.checked,
    }) });
    showImageSettings(settings);
    await loadExportFmt();
    $("#imageStatus").textContent = "Bild-Einstellungen gespeichert.";
  } catch (error) {
    $("#imageStatus").textContent = error.message;
  } finally {
    form.api_key.value = "";
    button.disabled = false;
  }
};

const sharingDialog = $("#shareDlg");
const shareUserForm = $("#shareUserForm");
const shareStatus = $("#shareStatus");
const shareCommentsList = $("#shareCommentsList");
const shareCommentForm = $("#shareCommentForm");
let sharingSong = null;

function fmtShareTs(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

async function loadShareComments(sid) {
  if (!shareCommentsList || !sid) return;
  try {
    const items = await api(`/api/songs/${encodeURIComponent(sid)}/comments`);
    if (sharingSong !== sid) return;
    if (!items.length) {
      shareCommentsList.innerHTML = '<p class="small">Noch kein Demo-Feedback vorhanden.</p>';
      return;
    }
    shareCommentsList.replaceChildren(...items.map((c) => {
      const art = document.createElement("article");
      art.className = "demo-chat-msg" + (c.author_role === "owner" ? " is-owner" : "");
      const head = document.createElement("div");
      head.className = "demo-msg-head";
      const strong = document.createElement("strong");
      strong.textContent = c.author_name;
      const badge = document.createElement("span");
      badge.className = "demo-role" + (c.author_role === "owner" ? " owner" : "");
      badge.textContent = c.author_role === "owner" ? "Artist" : "Gast";
      head.append(strong, badge);
      if (c.timestamp_sec !== null && c.timestamp_sec !== undefined) {
        const ts = document.createElement("span");
        ts.className = "demo-ts-pill";
        ts.textContent = `⏱ ${fmtShareTs(c.timestamp_sec)}`;
        head.append(ts);
      }
      const when = document.createElement("span");
      when.className = "demo-msg-time";
      when.textContent = (c.created_at || "").replace("T", " ").slice(0, 16);
      const del = document.createElement("button");
      del.type = "button";
      del.className = "sek mini";
      del.textContent = "✕";
      del.title = "Kommentar löschen";
      del.onclick = async () => {
        await api(`/api/songs/${encodeURIComponent(sid)}/comments/${encodeURIComponent(c.id)}`, { method: "DELETE" });
        loadShareComments(sid);
      };
      head.append(when, del);
      const body = document.createElement("p");
      body.textContent = c.message;
      art.append(head, body);
      return art;
    }));
  } catch (err) {
    shareCommentsList.textContent = err.message;
  }
}

function showSharing(data) {
  $("#shareRecipients").replaceChildren(...data.recipients.map(username => {
    const item = document.createElement("li");
    item.append(document.createTextNode(`@${username} `));
    const button = document.createElement("button");
    button.type = "button";
    button.className = "sek";
    button.textContent = "Entfernen";
    button.onclick = () => changeSharing(`/sharing/${encodeURIComponent(username)}`, "DELETE");
    item.append(button);
    return item;
  }));
  $("#enableLink").hidden = !!data.public_path;
  $("#shareLinkBox").hidden = !data.public_path;
  $("#shareLink").value = data.public_path ? new URL(data.public_path, location.origin).href : "";
}

async function changeSharing(path, method = "GET", body) {
  const id = sharingSong;
  shareStatus.textContent = "";
  try {
    const data = await api(`/api/songs/${encodeURIComponent(id)}${path}`, { method, body });
    if (sharingSong === id) showSharing(data);
    return true;
  } catch (error) {
    if (sharingSong === id) shareStatus.textContent = error.message;
    return false;
  }
}

function openSharing(song) {
  sharingSong = song.id;
  $("#shareSongTitle").textContent = song.title || song.caption;
  shareUserForm.reset();
  shareCommentForm?.reset();
  showSharing({ recipients: [], public_path: null });
  sharingDialog.showModal();
  changeSharing("/sharing");
  loadShareComments(song.id);
}

shareCommentForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!sharingSong) return;
  const msg = shareCommentForm.elements.message.value.trim();
  if (!msg) return;
  try {
    await api(`/api/songs/${encodeURIComponent(sharingSong)}/comments`, {
      method: "POST",
      body: JSON.stringify({ message: msg }),
    });
    shareCommentForm.reset();
    loadShareComments(sharingSong);
  } catch (err) {
    shareStatus.textContent = err.message;
  }
});

shareUserForm.onsubmit = async (event) => {
  event.preventDefault();
  const input = shareUserForm.elements.username;
  if (await changeSharing("/sharing", "POST", JSON.stringify({ username: input.value }))) input.value = "";
};
$("#enableLink").onclick = () => changeSharing("/public-link", "POST");
$("#disableLink").onclick = () => changeSharing("/public-link", "DELETE");
$("#copyLink").onclick = async () => {
  const input = $("#shareLink");
  input.select();
  try {
    await navigator.clipboard.writeText(input.value);
    shareStatus.textContent = "Link kopiert.";
  } catch {
    shareStatus.textContent = "Der Link ist markiert und kann mit Strg+C kopiert werden.";
  }
};

$("#sharedSongs").onclick = async () => {
  const list = $("#sharedList");
  list.textContent = "Lade Freigaben …";
  $("#sharedDlg").showModal();
  try {
    const shared = await api("/api/shared");
    list.replaceChildren(...shared.map(song => {
      const section = document.createElement("section");
      section.className = "shared-song";
      const heading = document.createElement("h3");
      heading.textContent = song.title;
      const sender = document.createElement("p");
      sender.textContent = `Geteilt von @${song.sender}`;
      section.append(heading, sender);
      if (song.cover_url) {
        const cover = document.createElement("img");
        cover.className = "cover-preview";
        cover.alt = "Songcover";
        cover.src = song.cover_url;
        section.append(cover);
      }
      const player = document.createElement("audio");
      player.controls = true;
      player.preload = "none";
      player.src = song.audio_url;
      section.append(player);
      return section;
    }));
    if (!shared.length) list.textContent = "Es wurden noch keine Songs mit dir geteilt.";
  } catch (error) {
    list.textContent = error.message;
  }
};
