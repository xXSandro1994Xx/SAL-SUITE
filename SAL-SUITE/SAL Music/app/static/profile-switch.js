(() => {
  const slash = String.fromCharCode(47);
  const musicBase = new URL(document.currentScript.dataset.musicBase, location.href);
  const stayOnPage = document.currentScript.dataset.stayOnPage === "true";
  const videoBase = new URL(document.currentScript.dataset.videoBase || slash + "SALVideos" + slash, location.origin);
  const socialBase = new URL(document.currentScript.dataset.socialBase || slash + "SALSocial" + slash, location.origin);
  const script = document.currentScript;
  const publicBase = (name, fallback) => {
    const platform = name.replace("Public", "");
    const local = script.dataset.platform === platform;
    if (local) {
      const m = location.pathname.match(new RegExp("^" + slash + "(SALVideos|SALMUSIC|SALMusic|SALSocial)(?:" + slash + "|$)", "i"));
      return new URL(m ? slash + m[1] + slash : slash, location.origin);
    }
    const url = new URL(script.dataset[name] || fallback, location.href);
    if (!url.pathname.endsWith(slash)) url.pathname += slash;
    return url;
  };
  const musicPublic = publicBase("musicPublic", musicBase);
  const videoPublic = publicBase("videoPublic", videoBase);
  const socialPublic = publicBase("socialPublic", socialBase);
  const musicLink = path => new URL(path, musicPublic);
  const videoLink = path => new URL(path, videoPublic);
  const socialLink = path => new URL(path, socialPublic);
  const isVideo = script.dataset.platform === "video";
  const musicUrl = path => new URL(path, musicPublic);
  const videoUrl = path => new URL(path, videoPublic);
  const socialUrl = path => new URL(path, socialPublic);
  const loginLink = base => {
    const url = new URL("login", base);
    url.searchParams.set("next", location.href);
    return url;
  };
  let switching = false;
  const loads = new WeakMap();

  async function get(url, platform, login) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch(url, { credentials: "include", headers: { Accept: "application/json" }, signal: controller.signal });
      if (!response.ok) {
        const error = new Error(response.status === 401
          ? `Bitte zusätzlich bei ${platform} anmelden.`
          : `${platform}: HTTP ${response.status}`);
        if (response.status === 401) error.login = login;
        throw error;
      }
      return await response.json();
    } catch (error) {
      if (error.name === "AbortError") throw new Error(`${platform}: Zeitüberschreitung.`);
      if (error instanceof TypeError) throw new Error(`${platform}: Verbindung fehlgeschlagen.`);
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }

  async function post(url, body) {
    const response = await fetch(url, {
      method: "POST", body, credentials: "include", headers: { Accept: "application/json" }
    });
    if (!response.ok) {
      let detail = `HTTP ${response.status}`;
      if ((response.headers.get("content-type") || "").includes("application/json")) {
        const data = await response.json();
        detail = data.detail || data.error || detail;
      }
      throw new Error(detail);
    }
    return response.json();
  }

  function normKeys(...vals) {
    const out = new Set();
    for (const v of vals) {
      const s = String(v || "").trim().replace(/^@+/, "").toLowerCase();
      if (!s) continue;
      out.add(s);
      const compact = s.replace(/[^a-z0-9äöüß]+/g, "");
      if (compact.length >= 3) out.add(compact);
    }
    return out;
  }

  function hasKeyOverlap(a, b) {
    for (const k of a) if (b.has(k)) return true;
    return false;
  }

  function groupProfiles(artists = [], channels = [], pages = [], labels = []) {
    const fpArtToCh = new Map();
    const fpChToArt = new Map();
    for (const page of (pages || [])) {
      if (page.music_artist_id && page.video_channel_id) {
        if (!fpArtToCh.has(page.music_artist_id)) fpArtToCh.set(page.music_artist_id, page.video_channel_id);
        if (!fpChToArt.has(page.video_channel_id)) fpChToArt.set(page.video_channel_id, page.music_artist_id);
      }
    }
    const usedChannels = new Set();
    const groups = (artists || []).map(artist => {
      const linkedCid = artist.video_channel_id || fpArtToCh.get(artist.id) || null;
      let channel = (channels || []).find(item =>
        !usedChannels.has(item.id) && (
          (linkedCid && item.id === linkedCid && (!item.music_artist_id || item.music_artist_id === artist.id)) ||
          (item.music_artist_id && item.music_artist_id === artist.id && (!linkedCid || linkedCid === item.id)) ||
          (fpChToArt.get(item.id) === artist.id)
        )
      );
      if (!channel && !artist.video_channel_id) {
        const aKeys = normKeys(artist.name, artist.handle);
        if (aKeys.size) {
          channel = (channels || []).find(item =>
            !usedChannels.has(item.id) && !item.music_artist_id && !item.is_profile_channel &&
            hasKeyOverlap(aKeys, normKeys(item.title, item.name))
          );
        }
      }
      if (channel) usedChannels.add(channel.id);
      return { artist, channel, pages: [] };
    });
    for (const label of (labels || [])) {
      const channel = (channels || []).find(item => label.video_channel_id && item.id === label.video_channel_id && !usedChannels.has(item.id));
      if (channel) usedChannels.add(channel.id);
      groups.push({ label, channel, pages: [] });
    }
    for (const channel of (channels || [])) {
      if (!usedChannels.has(channel.id)) groups.push({ channel, pages: [] });
    }
    for (const page of (pages || [])) {
      let group = groups.find(item => {
        const matchArtist = Boolean(page.music_artist_id && item.artist?.id === page.music_artist_id);
        const matchLabel = Boolean(page.music_label_id && item.label?.id === page.music_label_id);
        const itemChannelId = item.channel?.id || item.artist?.video_channel_id || item.label?.video_channel_id;
        const matchChannel = Boolean(page.video_channel_id && itemChannelId === page.video_channel_id);
        if (!matchArtist && !matchLabel && !matchChannel) return false;
        if (page.music_artist_id && item.artist && item.artist.id !== page.music_artist_id) return false;
        if (page.music_label_id && item.label && item.label.id !== page.music_label_id) return false;
        if (page.video_channel_id && item.channel && item.channel.id !== page.video_channel_id) return false;
        return true;
      });
      if (!group) {
        const pKeys = normKeys(page.name, page.nickname, page.handle);
        if (pKeys.size) {
          group = groups.find(item => {
            if (item.channel?.is_profile_channel) return false;
            const gKeys = normKeys(item.artist?.name, item.artist?.handle, item.label?.name, item.channel?.title, item.channel?.name);
            return hasKeyOverlap(pKeys, gKeys);
          });
        }
      }
      if (group) group.pages.push(page);
      else groups.push({ pages: [page] });
    }
    return groups;
  }

  function updateVideoHeader(data) {
    const channel = data.channels.find(item => item.id === data.selected);
    const label = document.getElementById("current-channel");
    const avatar = document.getElementById("current-avatar");
    if (!channel || !label || !avatar) return;
    label.textContent = `${channel.title} @${channel.name}`;
    if (channel.avatar_url) {
      const image = document.createElement("img");
      image.src = channel.avatar_url; image.alt = "";
      image.style.cssText = "width:42px;height:42px;border-radius:50%;object-fit:cover;margin:-10px";
      avatar.replaceChildren(image);
    }
  }

  function addAction(row, label, title, selected, action) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label + (selected ? " ✓" : "");
    button.setAttribute("aria-label", `${label}: ${title}`);
    button.style.cssText = "display:inline-block;width:auto;padding:5px 9px;margin:2px;font-size:12px";
    button.addEventListener("click", async () => {
      if (switching) return;
      switching = true;
      button.disabled = true;
      const status = row.closest("[data-profile-switch]").querySelector("[data-profile-switch-status]");
      try { await action(); }
      catch (error) {
        status.textContent = `Profilwechsel fehlgeschlagen: ${error.message}`;
      } finally {
        switching = false;
        button.disabled = false;
      }
    });
    row.append(button);
  }

  async function choose(group, target, artistData, socialData, page, menu) {
    const warnings = [];
    let fanpageResult;
    if (group.label) {
      try {
        await post(musicUrl("cp/label/select"), new URLSearchParams({
          label_id: group.label.id, csrf_token: artistData.csrf_token
        }));
      } catch (error) {
        if (target === "label") throw error;
        warnings.push(`Label: ${error.message}`);
      }
    }
    if (group.artist) {
      try {
        await post(musicUrl("cp/artist/select"), new URLSearchParams({
          artist_id: group.artist.id, csrf_token: artistData.csrf_token
        }));
      } catch (error) {
        if (target === "artist") throw error;
        warnings.push(`Artist: ${error.message}`);
      }
    }
    if (group.channel) {
      try { await post(videoUrl(`channels/${group.channel.id}/select`)); }
      catch (error) {
        if (target === "channel") throw error;
        warnings.push(`Channel: ${error.message}`);
      }
    } else if (group.artist?.video_channel_id) {
      warnings.push("Der verknüpfte Video-Channel ist mit diesem Video-Konto nicht verfügbar.");
    }
    if (group.channel?.music_artist_id && !group.artist) {
      warnings.push("Das verknüpfte Artist-Profil ist mit diesem Music-Konto nicht verfügbar.");
    }
    const linkedPage = page || (group.pages.length === 1 ? group.pages[0] : null);
    if (linkedPage) {
      try {
        fanpageResult = await post(socialUrl("api/profile/fanpage-select"), new URLSearchParams({
          page_id: linkedPage.id, csrf_token: socialData.csrf_token
        }));
      } catch (error) {
        if (target === "fanpage") throw error;
        warnings.push(`Fanpage: ${error.message}`);
      }
    }
    if (script.dataset.platform === "social") {
      if (!fanpageResult?.nickname) throw new Error("Keine passende SAL-Social-Fanpage verfügbar.");
      location.assign(socialLink("@" + encodeURIComponent(fanpageResult.nickname)).href);
      return;
    }
    if (warnings.length) alert(`Nicht alle Profile konnten gewechselt werden:\n${warnings.join("\n")}`);
    if (stayOnPage) {
      window.dispatchEvent(new Event("music:profile-selected"));
      await load(menu);
      if (menu.isConnected && menu.open) {
        menu.querySelector("[data-profile-switch-status]").prepend(document.createTextNode("Profil gewechselt. Das Backend-Konto bleibt unverändert. "));
      }
      return;
    }
    if (target === "label") {
      location.assign(isVideo
        ? videoLink(group.channel ? "my" : "label/" + group.label.id).href
        : musicLink("cp/label?label_id=" + group.label.id).href);
    } else if (target === "artist") {
      const destination = musicLink("cp/artist").href;
      if (window.salMusicNavigate && new URL(destination).origin === location.origin) await window.salMusicNavigate(destination);
      else location.assign(destination);
    } else if (target === "channel") {
      location.assign(videoLink("my").href);
    } else {
      location.assign(socialLink("@" + encodeURIComponent(fanpageResult.nickname)).href);
    }
  }

  async function selectAccountProfile(artistData, channelData, menu) {
    if (script.dataset.platform === "social") {
      const social = await get(socialUrl("api/profile/fanpage-choices"), "SAL Social");
      const result = await post(socialUrl("api/profile/fanpage-select"), new URLSearchParams({page_id: social.master_id, csrf_token: social.csrf_token}));
      location.assign(socialLink("@" + encodeURIComponent(result.nickname)).href);
      return;
    }
    const warnings = [];
    const onVideo = isVideo;
    if (artistData?.csrf_token) {
      try {
        await post(musicUrl("cp/profile/select"), new URLSearchParams({
          csrf_token: artistData.csrf_token
        }));
      } catch (error) {
        if (!onVideo) throw error;
        warnings.push(`SAL Music Profil: ${error.message}`);
      }
    }
    if (channelData && Array.isArray(channelData.channels)) {
      try {
        await post(videoUrl("account/select-profile"), new URLSearchParams());
      } catch (error) {
        if (onVideo) throw error;
        warnings.push(`SAL Videos Profil: ${error.message}`);
      }
    }
    if (warnings.length) alert(`Nicht alle Plattform-Profile konnten gewechselt werden:\n${warnings.join("\n")}`);
    if (stayOnPage) {
      window.dispatchEvent(new Event("music:profile-selected"));
      await load(menu);
      if (menu.isConnected && menu.open) {
        menu.querySelector("[data-profile-switch-status]").prepend(document.createTextNode("Auf Account-Profil gewechselt. "));
      }
      return;
    }
    if (onVideo) {
      location.assign(videoLink("my").href);
    } else {
      const destination = musicLink("cp/user").href;
      if (window.salMusicNavigate && new URL(destination).origin === location.origin) await window.salMusicNavigate(destination);
      else location.assign(destination);
    }
  }

  async function load(menu) {
    const content = menu.querySelector("[data-profile-switch-choices]");
    const status = menu.querySelector("[data-profile-switch-status]");
    const generation = (loads.get(menu) || 0) + 1;
    loads.set(menu, generation);
    content.textContent = "Profile werden geladen …";
    status.textContent = "";
    const results = [null, null, null];
    function render() {
      if (!menu.isConnected || !menu.open || loads.get(menu) !== generation) return;
      const [artistResult, channelResult, socialResult] = results;
      const artists = artistResult?.status === "fulfilled" ? artistResult.value : { artists: [] };
      const channels = channelResult?.status === "fulfilled" ? channelResult.value : { channels: [] };
      const social = socialResult?.status === "fulfilled" ? socialResult.value : { pages: [] };
      if (channelResult?.status === "fulfilled") updateVideoHeader(channels);
      content.replaceChildren();
      const profileChannel = (channels.channels || []).find(item => item.is_profile_channel) || null;
      const otherChannels = (channels.channels || []).filter(item => !item.is_profile_channel);
      const hasAccountProfile = Boolean(artists.account_profile || profileChannel || social.master_id);
      const fallbackForm = menu.querySelector("[data-account-profile-fallback], form[action$='/account/select-profile']");
      if (fallbackForm) fallbackForm.hidden = hasAccountProfile;
      const onVideo = isVideo;
      if (hasAccountProfile) {
        const profTitle = profileChannel?.title || artists.account_profile?.username || "Account-Profil";
        const profRow = document.createElement("div");
        profRow.style.cssText = "display:flex;align-items:center;gap:4px;flex-wrap:wrap;padding:8px 4px;margin-bottom:4px;border-bottom:1px solid #8885;background:rgba(225,29,72,.08);border-radius:8px";
        const heading = document.createElement("div");
        heading.style.cssText = "display:flex;align-items:center;gap:8px;min-width:0;flex:1 1 110px";
        const avatar = document.createElement(profileChannel?.avatar_url ? "img" : "span");
        avatar.style.cssText = "width:32px;height:32px;flex:none;border-radius:50%;object-fit:cover;display:grid;place-items:center;background:#be123c;color:white;font-weight:800";
        if (profileChannel?.avatar_url) { avatar.src = profileChannel.avatar_url; avatar.alt = ""; }
        else avatar.textContent = profTitle.slice(0, 1).toUpperCase();
        const textWrap = document.createElement("div");
        textWrap.style.cssText = "min-width:0;line-height:1.25";
        const name = document.createElement("span");
        name.style.cssText = "display:block;overflow-wrap:anywhere;font-weight:700";
        name.textContent = profTitle;
        const sub = document.createElement("small");
        sub.style.cssText = "display:block;font-size:11px;opacity:.78";
        sub.textContent = "Account-Profil" + (profileChannel?.name ? ` · @${profileChannel.name}` : "");
        textWrap.append(name, sub);
        heading.append(avatar, textWrap);
        profRow.append(heading);
        const isActive = onVideo
          ? Boolean(profileChannel && profileChannel.id === channels.selected)
          : Boolean(artists.account_profile?.active);
        addAction(profRow, "👤 Profil", profTitle, isActive, async () => {
          if (results.some(result => !result)) status.textContent = "Account-Profil wird auf beiden Plattformen aktiviert …";
          await requestsDone;
          const aData = results[0].status === "fulfilled" ? results[0].value : null;
          const cData = results[1].status === "fulfilled" ? results[1].value : null;
          await selectAccountProfile(aData, cData, menu);
        });
        content.append(profRow);
      }
      const groups = groupProfiles(artists.artists, otherChannels, social.pages, artists.labels || []);
      if (!groups.length && !hasAccountProfile) {
        content.textContent = results.some(result => !result) ? "Profile werden geladen …" :
          results.some(result => result.status === "fulfilled") ? "Keine verfügbaren Profile gefunden." : "Profile konnten nicht geladen werden.";
      }
      for (const group of groups) {
        const title = group.label?.name || group.artist?.name || group.channel?.title || group.pages[0].name;
        const row = document.createElement("div");
        row.style.cssText = "display:flex;align-items:center;gap:4px;flex-wrap:wrap;padding:8px 3px;border-bottom:1px solid #8885";
        const heading = document.createElement("div");
        heading.style.cssText = "display:flex;align-items:center;gap:8px;min-width:0;flex:1 1 110px";
        const imageUrl = (group.label?.profile_image_filename || group.artist?.profile_image_filename)
          ? musicUrl("media/" + (group.label?.profile_image_filename || group.artist.profile_image_filename)).href
          : group.channel?.avatar_url || (group.pages[0]?.avatar ? socialUrl("static/uploads/" + encodeURIComponent(group.pages[0].avatar)).href : "");
        const avatar = document.createElement(imageUrl ? "img" : "span");
        avatar.style.cssText = "width:32px;height:32px;flex:none;border-radius:50%;object-fit:cover;display:grid;place-items:center;background:#6850a6;color:white";
        if (imageUrl) { avatar.src = imageUrl; avatar.alt = ""; }
        else avatar.textContent = title.slice(0, 1).toUpperCase();
        const name = document.createElement("span");
        name.style.cssText = "overflow-wrap:anywhere;font-weight:700";
        name.textContent = title;
        heading.append(avatar, name);
        row.append(heading);
        if (group.artist) addAction(row, "Artist", title, group.artist.id === artists.selected, () => selectProfile("artist", group.artist.id));
        if (group.label) addAction(row, "Label", title, group.label.id === artists.selected_label, () => selectProfile("label", group.label.id));
        if (group.channel) addAction(row, group.channel.is_profile_channel ? "👤 Profil" : "Channel", title, group.channel.id === channels.selected, () => selectProfile("channel", group.channel.id));
        for (const page of group.pages) addAction(row, "Fanpage", page.name, page.id === social.selected, () => selectProfile("fanpage", page.id));
        content.append(row);
      }
      status.replaceChildren();
      if (Array.isArray(social.warnings)) {
        for (const warning of social.warnings) {
          if (typeof warning === "string") status.append(document.createTextNode(`${warning} `));
        }
      }
      for (const result of results) {
        if (result?.status !== "rejected") continue;
        const message = document.createElement("span");
        message.textContent = `${result.reason.message} `;
        status.append(message);
        if (result.reason.login) {
          const link = document.createElement("a");
          link.href = result.reason.login.href;
          link.textContent = "Anmelden";
          status.append(link, document.createTextNode(" "));
        }
      }
    }
    const requests = [
      [musicUrl("api/profile/artist-choices"), "SAL Music", loginLink(musicPublic)],
      [videoUrl("api/channels"), "SAL Videos", loginLink(videoPublic)],
      [socialUrl("api/profile/fanpage-choices"), "SAL Social", loginLink(socialPublic)]
    ];
    const requestsDone = Promise.all(requests.map(async ([url, platform, login], index) => {
      try { results[index] = { status: "fulfilled", value: await get(url, platform, login) }; }
      catch (reason) { results[index] = { status: "rejected", reason }; }
      render();
    }));
    async function selectProfile(target, id) {
      if (results.some(result => !result)) status.textContent = "Verknüpfte Profile werden geprüft …";
      await requestsDone;
      const artists = results[0].status === "fulfilled" ? results[0].value : { artists: [] };
      const channels = results[1].status === "fulfilled" ? results[1].value : { channels: [] };
      const social = results[2].status === "fulfilled" ? results[2].value : { pages: [] };
      const group = groupProfiles(artists.artists, channels.channels, social.pages, artists.labels || []).find(item =>
        target === "artist" ? item.artist?.id === id :
        target === "label" ? item.label?.id === id :
        target === "channel" ? item.channel?.id === id : item.pages.some(page => page.id === id));
      if (!group) throw new Error("Das Profil ist nicht mehr verfügbar.");
      const page = target === "fanpage" ? group.pages.find(item => item.id === id) : null;
      await choose(group, target, artists, social, page, menu);
    }
    await requestsDone;
  }

  document.addEventListener("toggle", event => {
    const menu = event.target;
    if (menu.matches?.("[data-profile-switch]") && menu.open) {
      load(menu).catch(error => {
        menu.querySelector("[data-profile-switch-status]").textContent = `Profile konnten nicht geladen werden: ${error.message}`;
      });
    }
  }, true);

  let musicHeaderRequest = 0;
  function renderVideoChannelsWidget(data) {
    const channels = Array.isArray(data?.channels) ? data.channels : [];
    const active = channels.find(item => item.id === data.selected) || channels[0] || null;

    // 1. Video-Channel-Karte direkt im SAL-Music Profil-Menü oben rechts
    const menuSlot = document.getElementById("music-menu-video-channel");
    if (menuSlot && active) {
      menuSlot.replaceChildren();
      const card = document.createElement("a");
      card.className = "profile-video-card";
      card.href = videoLink("@" + encodeURIComponent(active.name)).href;
      const av = document.createElement(active.avatar_url ? "img" : "span");
      av.style.cssText = "width:32px;height:32px;border-radius:50%;object-fit:cover;flex:none;display:grid;place-items:center;background:#be123c;color:#fff;font-weight:800;font-size:13px";
      if (active.avatar_url) { av.src = active.avatar_url; av.alt = ""; }
      else av.textContent = (active.title || "V").slice(0, 1).toUpperCase();
      const info = document.createElement("span");
      info.style.cssText = "min-width:0;flex:1";
      const t = document.createElement("strong");
      t.style.cssText = "display:block;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap";
      t.textContent = "📺 " + active.title;
      const s = document.createElement("small");
      s.style.cssText = "display:block;font-size:11.5px;opacity:.8";
      s.textContent = "Video-Kanal · @" + active.name + " ↗";
      info.append(t, s);
      card.append(av, info);
      menuSlot.append(card);
      menuSlot.hidden = false;
    }

    // 2. Alle Video-Kanäle im Benutzer-Menü (/cp/user) anzeigen
    const accGrid = document.getElementById("account-video-channels");
    if (accGrid) {
      accGrid.replaceChildren();
      if (!channels.length) {
        const p = document.createElement("p");
        p.className = "muted";
        p.style.margin = "6px 0 0";
        p.textContent = "Noch kein SAL-Video-Kanal für dieses Konto vorhanden.";
        accGrid.append(p);
        return;
      }
      for (const ch of channels) {
        const card = document.createElement("article");
        card.className = "sal-ch-card";
        const head = document.createElement("div");
        head.className = "sal-ch-card-head";
        const av = document.createElement(ch.avatar_url ? "img" : "span");
        if (ch.avatar_url) { av.src = ch.avatar_url; av.alt = ""; }
        else { av.className = "sal-ch-card-ph"; av.textContent = (ch.title || "V").slice(0, 1).toUpperCase(); }
        const meta = document.createElement("div");
        meta.style.minWidth = "0";
        const name = document.createElement("strong");
        name.style.display = "block";
        name.textContent = ch.title + (ch.id === data.selected ? " ✓" : "");
        const sub = document.createElement("small");
        sub.className = "muted";
        sub.textContent = "@" + ch.name + (ch.is_profile_channel ? " · Profil-Kanal" : " · Video-Kanal");
        meta.append(name, sub);
        head.append(av, meta);

        const acts = document.createElement("div");
        acts.className = "sal-ch-actions";
        const viewLink = document.createElement("a");
        viewLink.className = "button";
        viewLink.href = videoLink("@" + encodeURIComponent(ch.name)).href;
        viewLink.textContent = "▶ Kanal ansehen ↗";
        const studioLink = document.createElement("a");
        studioLink.className = "button secondary";
        studioLink.href = videoLink("studio").href;
        studioLink.textContent = "🎬 Video-Studio ↗";
        acts.append(viewLink, studioLink);
        card.append(head, acts);
        accGrid.append(card);
      }
    }
  }

  async function updateMusicHeader() {
    const display = document.getElementById("music-profile-display");
    const accGrid = document.getElementById("account-video-channels");
    if (!display && !accGrid) return;
    const request = ++musicHeaderRequest;
    try {
      const data = await get(videoUrl("api/channels"), "SAL Videos");
      if (request !== musicHeaderRequest) return;
      renderVideoChannelsWidget(data);
      if (display && display.isConnected && display.dataset.artistActive !== "true") {
        const channel = data.channels.find(item => item.is_profile_channel) || data.channels.find(item => item.id === data.selected) || data.channels[0];
        if (channel) {
          display.textContent = channel.title;
          const sub = document.getElementById("music-profile-sub");
          if (sub) sub.textContent = (channel.is_profile_channel ? "Account-Profil · @" : "Video-Kanal · @") + channel.name;
          if (channel.avatar_url) {
            const avatar = document.getElementById("music-profile-avatar");
            const summary = document.querySelector(".profile-icon");
            for (const element of [avatar, summary]) if (element) {
              if (element.querySelector("img")?.src === new URL(channel.avatar_url, location.href).href) continue;
              const image = document.createElement("img");
              image.src = channel.avatar_url; image.alt = "";
              image.style.cssText = "width:100%;height:100%;object-fit:cover;border-radius:50%";
              element.replaceChildren(image);
            }
          }
        }
      }
    } catch (_) {
      if (accGrid && accGrid.textContent.includes("geladen")) {
        accGrid.innerHTML = `<p class="muted" style="margin:6px 0 0">Melde dich einmal kurz bei <a href="${loginLink(videoPublic).href}" style="text-decoration:underline">SAL Videos</a> an, um deine Video-Kanäle hier anzuzeigen.</p>`;
      }
    }
  }
  updateMusicHeader();
  new MutationObserver(updateMusicHeader).observe(document.body, { childList: true });

  if (document.getElementById("current-channel")) {
    get(videoUrl("api/channels"), "SAL Videos").then(updateVideoHeader).catch(error => console.error(error));
  }
})();
