(() => {
  if (window.__salRichEditorLoaded) return;
  window.__salRichEditorLoaded = true;

  const EMOJI_CATEGORIES = {
    'Smileys': ['😀','😁','😂','🤣','😃','😄','😅','😆','😉','😊','😋','😎','😍','😘','🥰','😗','😙','😚','🙂','🤗','🤩','🤔','🤨','😐','😑','😶','🙄','😏','😣','😥','😮','🤐','😯','😪','😫','🥱','😴','😌','😛','😜','😝','🤤','😒','😓','😔','😕','🙃','🤑','😲','☹️','🙁','😖','😞','😟','😤','😢','😭','😦','😧','😨','😩','🤯','😬','😰','😱','🥵','🥶','😳','🤪','😵','😷','🤒','🤕','🤢','🤮','🤧','😇','🥳','🥺','🤠','🤡','🤫','🤭','🧐','🤓','😈','👿','💀','💩','👻',' alien'.trim(),'🤖','🎃'],
    'Gesten & Liebe': ['👍','👎','👌','✌️','🤞','🤟','🤘','🤙','👈','👉','👆','👇','☝️','✋','🤚','🖐️','🖖','👋','🤏','💪','🙏','👏','🤝','👐','🙌','🤲','❤️','🧡','💛','💚','💙','💜','🖤','🤍','🤎','💔','❣️','💕','💞','💓','💗','💖','💘','💝','💟','🔥','✨','💫','💥','💯','🎉','🎊','🎈'],
    'Musik & Studio': ['🎵','🎶','🎤','🎧','🎙️','📻','🎹','🥁','🎷','🎺','🎸','🪕','🎬','🎥','📹','📷','📸','📺','🔴','▶️','⏭️','⏮️','⏸️','⏹️','🔊','🔉','🔇','🔔','📢','📣','💡','⚡','🎛️','🎚️'],
    'Alltag & Natur': ['☀️','🌙','⭐','🌟','⛅','☁️','🌧️','⛈️','🌈','❄️','🌸','🌺','🌻','🌹','🍀','🌿','🌱','🌲','🐶','🐱','🐭','🐹','🐰','🦊','🐻','🐼','🐨','🐯','🦁','🐸','🐵','🍕','🍔','🍟','🌮','🍩','🍪',' cake'.trim(),'☕','🍺','🥂','🍷','⚽','🏀','🎮','🚀','✈️','🚗','🏠','🌍','🇩🇪']
  };

  const ALL_EMOJIS = Object.values(EMOJI_CATEGORIES).flat();

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  // =========================================================================
  // 1. Emoji-Picker Popover (für alle Editoren, besonders Kommentare)
  // =========================================================================
  const picker = document.createElement('div');
  picker.className = 'sal-re-emoji-pop';
  picker.hidden = true;
  picker.innerHTML = `
    <div class="sal-re-emoji-top">
      <input type="search" class="sal-re-emoji-search" data-re-em-search placeholder="Emoji suchen …" autocomplete="off">
      <button type="button" class="sal-re-btn" data-re-em-close title="Schließen">✕</button>
    </div>
    <div class="sal-re-emoji-cats" data-re-em-cats></div>
    <div class="sal-re-emoji-grid" data-re-em-grid></div>
  `;
  document.body.appendChild(picker);

  let targetTextarea = null;
  let activeCat = 'Smileys';
  let searchQuery = '';

  const emSearch = picker.querySelector('[data-re-em-search]');
  const emCats = picker.querySelector('[data-re-em-cats]');
  const emGrid = picker.querySelector('[data-re-em-grid]');

  function insertAtCursor(el, snippet) {
    if (!el) return;
    const start = el.selectionStart ?? el.value.length;
    const end = el.selectionEnd ?? el.value.length;
    el.value = el.value.slice(0, start) + snippet + el.value.slice(end);
    const pos = start + snippet.length;
    el.selectionStart = el.selectionEnd = pos;
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.focus();
  }

  function wrapSelection(el, prefixTag, suffixTag, fallbackText) {
    if (!el) return;
    const start = el.selectionStart ?? el.value.length;
    const end = el.selectionEnd ?? el.value.length;
    const selected = el.value.slice(start, end) || fallbackText;
    const wrapped = `${prefixTag}${selected}${suffixTag}`;
    el.value = el.value.slice(0, start) + wrapped + el.value.slice(end);
    const pos = start + wrapped.length;
    el.selectionStart = el.selectionEnd = pos;
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.focus();
  }

  function renderEmojis() {
    const q = searchQuery.trim().toLowerCase();
    const list = q
      ? ALL_EMOJIS.filter(e => e.includes(q))
      : (EMOJI_CATEGORIES[activeCat] || ALL_EMOJIS);

    emGrid.replaceChildren(...list.map(em => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'sal-re-em-btn';
      b.textContent = em;
      b.addEventListener('click', () => {
        insertAtCursor(targetTextarea, em);
      });
      return b;
    }));
  }

  function renderCategories() {
    const cats = Object.keys(EMOJI_CATEGORIES);
    emCats.replaceChildren(...cats.map(cat => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'sal-re-cat-btn' + (!searchQuery && cat === activeCat ? ' is-active' : '');
      b.textContent = cat;
      b.addEventListener('click', () => {
        searchQuery = '';
        emSearch.value = '';
        activeCat = cat;
        renderCategories();
        renderEmojis();
      });
      return b;
    }));
  }

  function openEmojiPicker(anchorBtn, textarea) {
    targetTextarea = textarea;
    if (!picker.hidden && picker.dataset.forBtn === anchorBtn.dataset.reId) {
      picker.hidden = true;
      return;
    }
    picker.dataset.forBtn = anchorBtn.dataset.reId || '';
    const rect = anchorBtn.getBoundingClientRect();
    const w = Math.min(360, window.innerWidth * 0.94);
    const left = Math.min(window.innerWidth - w - 10, Math.max(10, rect.left));
    const top = rect.bottom + 360 < window.innerHeight ? (rect.bottom + 6) : Math.max(10, rect.top - 366);
    picker.style.left = left + 'px';
    picker.style.top = top + 'px';
    picker.hidden = false;
    renderCategories();
    renderEmojis();
    emSearch.focus();
  }

  emSearch.addEventListener('input', () => {
    searchQuery = emSearch.value;
    renderCategories();
    renderEmojis();
  });
  picker.querySelector('[data-re-em-close]').addEventListener('click', () => {
    picker.hidden = true;
  });
  document.addEventListener('click', ev => {
    if (!picker.hidden && !picker.contains(ev.target) && !ev.target.closest('[data-re-emoji-btn]')) {
      picker.hidden = true;
    }
  });

  // =========================================================================
  // 2. Formatierungs- & Emoji-Leiste an Textareas/Inputs einhängen
  // =========================================================================
  let idCounter = 0;

  function isTargetField(el) {
    if (!el || el.dataset.salReMounted === '1') return false;
    if (el.hasAttribute('data-no-richtext')) return false;
    if (el.closest && el.closest('.sal-re-emoji-pop, .sal-re-bar')) return false;
    if (el.id === 'video-description') return true;
    if (el.matches('textarea[name*=description i], textarea[name=body], textarea[data-rich-editor]')) return true;
    if (el.name === 'description') return true; // z. B. Playlist-Beschreibung
    if (el.matches && el.matches('#comments textarea[name="body"], #comments input[name="body"]')) return true;
    if (el.matches && el.matches('form[action*="/posts"] textarea, form[action*="post"] textarea[name="body"]')) return true;
    return false;
  }

  function mountEditorFor(el) {
    if (!isTargetField(el)) return;
    el.dataset.salReMounted = '1';
    const uid = 're_' + (++idCounter);

    // In kompakten Short-Kommentarfeldern nur einen winzigen Emoji-Button statt der großen Formatierungsleiste anzeigen
    if (el.closest && el.closest('.short-comment-panel')) {
      const emBtn = document.createElement('button');
      emBtn.type = 'button';
      emBtn.className = 'sal-re-btn';
      emBtn.textContent = '😊';
      emBtn.title = 'Emoji einfügen';
      emBtn.setAttribute('aria-label', 'Emoji einfügen');
      emBtn.dataset.reId = uid;
      emBtn.setAttribute('data-re-emoji-btn', '1');
      emBtn.style.cssText = 'flex:none;width:38px;height:38px;padding:0;border-radius:10px;background:#f1f5f9!important;color:#0f172a!important;border:1px solid #cbd5e1!important;font-size:18px;display:grid;place-items:center;cursor:pointer';
      emBtn.addEventListener('click', ev => {
        ev.preventDefault();
        openEmojiPicker(emBtn, el);
      });
      if (el.parentNode) el.parentNode.insertBefore(emBtn, el);
      return;
    }

    const bar = document.createElement('div');
    bar.className = 'sal-re-bar';
    bar.setAttribute('role', 'toolbar');
    bar.setAttribute('aria-label', 'Textformatierung & Emojis');

    const addBtn = (label, title, cls, onClick) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'sal-re-btn ' + (cls || '');
      b.innerHTML = label;
      b.title = title;
      b.setAttribute('aria-label', title);
      b.addEventListener('click', ev => {
        ev.preventDefault();
        onClick(b);
      });
      bar.appendChild(b);
      return b;
    };

    const addSep = () => {
      const s = document.createElement('span');
      s.className = 'sal-re-sep';
      bar.appendChild(s);
    };

    addBtn('<b>B</b>', 'Fett (**Text**)', '', () => wrapSelection(el, '**', '**', 'fetter Text'));
    addBtn('<i>I</i>', 'Kursiv (*Text*)', '', () => wrapSelection(el, '*', '*', 'kursiver Text'));
    addBtn('<u>U</u>', 'Unterstrichen (__Text__)', '', () => wrapSelection(el, '__', '__', 'unterstrichener Text'));
    addBtn('<s>S</s>', 'Durchgestrichen (~~Text~~)', '', () => wrapSelection(el, '~~', '~~', 'durchgestrichener Text'));
    addSep();
    addBtn('H2', 'Zwischenüberschrift', '', () => wrapSelection(el, '\n## ', '\n', 'Überschrift'));
    addBtn('Markieren', 'Text hervorheben', '', () => wrapSelection(el, '==', '==', 'Text'));
    addBtn('• Liste', 'Aufzählung (- Punkt)', '', () => wrapSelection(el, '\n- ', '', 'Listenpunkt'));
    addBtn('❝ Zitat', 'Zitat (> Text)', '', () => wrapSelection(el, '\n> ', '', 'Zitat'));
    addBtn('&lt;/&gt;', 'Code (`Code`)', '', () => wrapSelection(el, '`', '`', 'code'));
    addSep();

    const vid = document.getElementById('main-player');
    if (vid) {
      addBtn('⏱ Zeit', 'Aktuelle Videoposition einfügen', '', () => {
        const t = Math.max(0, Math.floor(vid.currentTime || 0));
        const m = Math.floor(t / 60);
        const s = t % 60;
        insertAtCursor(el, `${m}:${String(s).padStart(2, '0')} `);
      });
    }

    // Schnelle Top-Emojis + großer Emoji-Picker-Button
    ['😀','😂','❤️','🔥','👍','👏','🎵','✨'].forEach(em => {
      addBtn(em, `Emoji ${em} einfügen`, '', () => insertAtCursor(el, em));
    });

    const pickerBtn = addBtn('😊 Emojis', 'Großen Emoji-Picker öffnen', 'is-active', btn => {
      openEmojiPicker(btn, el);
    });
    pickerBtn.dataset.reId = uid;
    pickerBtn.setAttribute('data-re-emoji-btn', '1');

    if (el.parentNode) {
      el.parentNode.insertBefore(bar, el);
    }
  }

  function scanEditors() {
    document.querySelectorAll('textarea, input[name="body"]').forEach(el => {
      if (isTargetField(el)) mountEditorFor(el);
    });
  }

  // =========================================================================
  // 3. Formatierungen (**fett**, *kursiv*, __unterstrichen__, ~~durchgestrichen~~, > Zitat, `code`) rendern
  // =========================================================================
  function linkifyEscapedText(escapedText) {
    // Platzhalter schützen, die bereits als HTML-Tag eingefügt wurden
    const tokens = [];
    const protectedText = escapedText.replace(/<[^>]+>/g, m => {
      const key = `@@RETAG${tokens.length}@@`;
      tokens.push(m);
      return key;
    });

    const linked = protectedText.replace(/\b((?:https?:\/\/|www\.)[^\s<]+)/gi, fullMatch => {
      let urlPart = fullMatch;
      let trailing = '';
      while (urlPart.length > 0 && /[.,!?;:)\]]$/.test(urlPart)) {
        trailing = urlPart.slice(-1) + trailing;
        urlPart = urlPart.slice(0, -1);
      }
      if (!urlPart) return fullMatch;
      const href = /^https?:\/\//i.test(urlPart) ? urlPart : ('https://' + urlPart);
      return `<a href="${href}" target="_blank" rel="noopener noreferrer">${urlPart}</a>${trailing}`;
    });

    return linked.replace(/@@RETAG(\d+)@@/g, (_, idx) => tokens[Number(idx)] ?? '');
  }

  function formatPlainTextToHtml(rawText) {
    let s = esc(rawText);
    // Code `...`
    s = s.replace(/`([^`\n]+)`/g, '<code>$1</code>');
    // Fett **...**
    s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
    // Kursiv *...*
    s = s.replace(/(?<!\*)\*([^*\n]+)\*(?!\*)/g, '<em>$1</em>');
    // Unterstrichen __...__
    s = s.replace(/__([^_\n]+)__/g, '<u>$1</u>');
    // Durchgestrichen ~~...~~
    s = s.replace(/~~([^~\n]+)~~/g, '<del>$1</del>');
    s = s.replace(/==([^=\n]+)==/g, '<mark>$1</mark>');
    // Links automatisch erkennen & verlinken
    s = linkifyEscapedText(s);
    // Zeilenweise Zitate & Aufzählungen
    const lines = s.split('\n');
    const out = [];
    let inList = false;
    for (const line of lines) {
      const trim = line.trim();
      if (trim.startsWith('- ') || trim.startsWith('• ')) {
        if (!inList) { out.push('<ul>'); inList = true; }
        out.push(`<li>${trim.slice(2)}</li>`);
      } else {
        if (inList) { out.push('</ul>'); inList = false; }
        if (trim.startsWith('## ')) {
          out.push('<strong class="sal-re-heading">' + trim.slice(3) + '</strong>');
        } else if (trim.startsWith('&gt; ')) {
          out.push(`<blockquote>${trim.slice(5)}</blockquote>`);
        } else {
          out.push(line);
        }
      }
    }
    if (inList) out.push('</ul>');
    return out.join('\n').replace(/\n/g, '<br>');
  }

  function renderFormattedBlocks() {
    const selectors = [
      '#watch-desc-text',
      '#comment-list .c-item p',
      '.pl-hero p, .pl-desc, .playlist-description',
      '.post-body, .channel-post p, .live-description',
    ];
    document.querySelectorAll(selectors.join(',')).forEach(el => {
      if (el.dataset.salReFormatted === '1') return;
      if (el.closest && el.closest('.sal-re-bar, .sal-re-emoji-pop, form')) return;
      const txt = el.textContent || '';
      if (!txt.trim()) return;
      el.dataset.salReFormatted = '1';
      el.classList.add('sal-re-formatted');
      el.innerHTML = formatPlainTextToHtml(txt);
    });
  }

  function boot() {
    scanEditors();
    renderFormattedBlocks();
    new MutationObserver(() => {
      scanEditors();
      renderFormattedBlocks();
    }).observe(document.body, { childList: true, subtree: true });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
