(() => {
  const menu = document.getElementById('video-channel-switch');
  if (!menu) return;
  const choices = menu.querySelector('[data-video-channel-choices]');
  const slash = String.fromCharCode(47);
  const base = slash + 'SALVideos';

  async function load() {
    choices.textContent = 'Kanäle werden geladen …';
    try {
      const response = await fetch(base + slash + 'api' + slash + 'channels', { credentials: 'same-origin' });
      if (response.status === 401) {
        choices.textContent = 'Bitte zusätzlich bei SAL Videos anmelden.';
        return;
      }
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const data = await response.json();
      choices.replaceChildren();
      if (!data.channels.length) choices.textContent = 'Keine Video-Kanäle vorhanden.';
      for (const channel of data.channels) {
        const button = document.createElement('button');
        button.type = 'button';
        button.style.cssText = 'display:flex;align-items:center;gap:10px;width:100%;text-align:left';
        const avatar = document.createElement(channel.avatar_url ? 'img' : 'span');
        avatar.style.cssText = 'width:32px;height:32px;flex:none;border-radius:50%;object-fit:cover;display:grid;place-items:center;background:#6850a6;color:white';
        if (channel.avatar_url) { avatar.src = channel.avatar_url; avatar.alt = ''; }
        else avatar.textContent = channel.title.slice(0, 1).toUpperCase();
        const text = document.createElement('span');
        text.textContent = channel.title + ' (@' + channel.name + ')' + (channel.id === data.selected ? ' ✓' : '');
        button.append(avatar, text);
        button.addEventListener('click', async () => {
          button.disabled = true;
          try {
            const warning = await window.salProfileSwitch.selectVideo(channel);
            if (window.salMusicNavigate) {
              await window.salMusicNavigate(location.href, 'replace');
              if (warning) window.salProfileSwitch.showWarning(warning);
            } else {
              if (warning) alert(warning);
              location.reload();
            }
          } catch (error) {
            choices.textContent = 'Kanalwechsel fehlgeschlagen: ' + error.message;
          }
        });
        choices.append(button);
      }
    } catch (error) {
      choices.textContent = 'Kanäle konnten nicht geladen werden: ' + error.message;
    }
  }
  menu.addEventListener('toggle', () => { if (menu.open) load(); });
})();
