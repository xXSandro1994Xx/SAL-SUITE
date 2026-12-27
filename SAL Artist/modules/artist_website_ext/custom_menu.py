"""Custom-Menü-Verwaltung (Hauptmenü links, Footer-Menü rechts per Drag & Drop, Löschen, Name & Permalink)."""
import re
import urllib.parse
from typing import List, Tuple

from fastapi import Depends, Form, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import text

from modules.artist_website_ext.common import (
    STANDARD_PAGE_MAP,
    ensure_all_extension_tables,
    get_extension_flags,
    get_footer_menu_keys,
    get_hidden_menu_keys,
    get_menu_overrides,
    normalize_menu_slug,
)

RESERVED_SLUGS = {
    "impressum", "bild", "go", "konto", "sal-music", "api", "agency", "uploads", "static",
}

CUSTOM_MENU_UI_JS = r"""(() => {
  if (window.__salCustomMenuUiV6Loaded) return;
  window.__salCustomMenuUiV6Loaded = true;

  const menuEditor = document.querySelector('[data-menu-editor]');
  const menuList = menuEditor ? menuEditor.querySelector('[data-menu-list]') : null;
  const orderInput = menuEditor ? menuEditor.querySelector('input[name="order"]') : null;
  const toolbar = document.getElementById('sal-cm-toolbar');
  const footerBox = document.getElementById('sal-footer-drop-box');
  const footerList = document.getElementById('sal-footer-menu-list');
  const hiddenBar = document.getElementById('sal-hidden-menu-bar');
  if (!menuEditor || !menuList || !toolbar || !footerList) return;

  const artistId = toolbar.dataset.artistId;
  const dlg = document.getElementById('sal-cm-modal');
  const form = document.getElementById('sal-cm-form');
  const labelInp = document.getElementById('sal-cm-label');
  const urlInp = document.getElementById('sal-cm-url');
  const typeBadge = document.getElementById('sal-cm-type-badge');
  const msgEl = document.getElementById('sal-cm-msg');

  const editDlg = document.getElementById('sal-cm-edit-modal');
  const editForm = document.getElementById('sal-cm-edit-form');
  const editKeyInp = document.getElementById('sal-cm-edit-key');
  const editLabelInp = document.getElementById('sal-cm-edit-label');
  const editUrlInp = document.getElementById('sal-cm-edit-url');
  const editUrlWrap = document.getElementById('sal-cm-edit-url-wrap');
  const editHintEl = document.getElementById('sal-cm-edit-hint');
  const editMsgEl = document.getElementById('sal-cm-edit-msg');

  const stdKeys = new Set(['startseite', 'news', 'geschichte', 'fotos', 'musik', 'videos', 'shop', 'kontakt', 'impressum']);
  let allMetaMap = new Map();
  let hiddenKeysSet = new Set();
  let draggedKey = '';
  let draggedDom = null;
  let draggedFromFooter = false;

  function esc(s) {
    return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
  }

  function updateTypeBadge() {
    const val = (urlInp.value || '').trim();
    if (!val) {
      typeBadge.textContent = 'Typ wird automatisch erkannt (/name/ = intern · https:// = extern)';
      typeBadge.style.background = '#f1f5f9';
      typeBadge.style.color = '#475569';
      return;
    }
    if (/^https?:\/\//i.test(val)) {
      typeBadge.textContent = '🌐 Externer Link erkannt (öffnet in neuem Tab)';
      typeBadge.style.background = '#dbeafe';
      typeBadge.style.color = '#1e40af';
    } else {
      const norm = '/' + val.replace(/^\/+/, '');
      typeBadge.textContent = '🔗 Interner Website-Link erkannt → ' + norm;
      typeBadge.style.background = '#dcfce7';
      typeBadge.style.color = '#166534';
    }
  }

  urlInp?.addEventListener('input', updateTypeBadge);

  function refreshArrows() {
    const rows = Array.from(menuList.querySelectorAll('li[data-menu-key]'));
    rows.forEach((item, idx) => {
      const up = item.querySelector('[data-menu-move="up"]');
      const dn = item.querySelector('[data-menu-move="down"]');
      if (up) up.setAttribute('aria-disabled', idx === 0 ? 'true' : 'false');
      if (dn) dn.setAttribute('aria-disabled', idx === rows.length - 1 ? 'true' : 'false');
    });
  }

  function openEditModal(entry) {
    if (!editDlg) return;
    editMsgEl.textContent = '';
    editKeyInp.value = entry.key;
    editLabelInp.value = entry.label || '';
    editUrlInp.value = entry.target_url || '';
    if (entry.key === 'startseite') {
      editUrlWrap.style.display = 'none';
      editHintEl.textContent = 'Die Startseite bleibt immer unter / erreichbar. Hier kannst du den Menünamen anpassen.';
    } else {
      editUrlWrap.style.display = 'block';
      editHintEl.textContent = entry.is_custom
        ? 'Du kannst den Namen und das Ziel (/pfad/ oder https://...) anpassen.'
        : 'Wenn du den Permalink änderst (z. B. /ueber-mich), wird die Seite automatisch unter dem neuen Pfad erreichbar (und der alte leitet weiter).';
    }
    editDlg.showModal();
    editLabelInp.focus();
  }

  function renderHiddenBar() {
    if (!hiddenBar) return;
    const hList = Array.from(hiddenKeysSet);
    if (!hList.length) {
      hiddenBar.style.display = 'none';
      hiddenBar.innerHTML = '';
      return;
    }
    hiddenBar.style.display = 'flex';
    hiddenBar.innerHTML = '<span style="font-size:12px;color:#64748b;font-weight:700;">Ausgeblendet:</span>' + hList.map(k => {
      const m = allMetaMap.get(k) || { label: k };
      return `<button type="button" data-restore-key="${esc(k)}" style="background:#f1f5f9;color:#0f172a;border:1px solid #cbd5e1;padding:3px 9px;border-radius:999px;font-size:12px;cursor:pointer;">＋ ${esc(m.label || k)}</button>`;
    }).join('');
    hiddenBar.querySelectorAll('[data-restore-key]').forEach(btn => {
      btn.addEventListener('click', async () => {
        const k = btn.dataset.restoreKey;
        const fd = new FormData();
        fd.append('menu_key', k);
        fd.append('hidden', '0');
        const r = await fetch(`/api/artist-custom-menu/${encodeURIComponent(artistId)}/hide-item`, {
          method: 'POST',
          body: fd,
          credentials: 'same-origin',
        });
        if (r.ok) {
          await loadAndMountItems();
          await saveCombinedOrder();
        }
      });
    });
  }

  function applyHiddenState() {
    Array.from(menuList.querySelectorAll('li[data-menu-key]')).forEach(li => {
      const k = li.dataset.menuKey;
      li.style.display = hiddenKeysSet.has(k) ? 'none' : '';
    });
    renderHiddenBar();
  }

  function bindMainDragEvents(li) {
    li.setAttribute('draggable', 'true');
    li.addEventListener('dragstart', ev => {
      draggedKey = li.dataset.menuKey || '';
      draggedDom = li;
      draggedFromFooter = false;
      li.classList.add('is-dragging');
      try {
        ev.dataTransfer.effectAllowed = 'move';
        ev.dataTransfer.setData('text/plain', draggedKey);
      } catch (_) {}
    });
    li.addEventListener('dragend', () => {
      li.classList.remove('is-dragging');
      draggedKey = '';
      draggedDom = null;
      draggedFromFooter = false;
      if (footerBox) {
        footerBox.style.borderColor = '#cbd5e1';
        footerBox.style.background = '#f8fafc';
      }
    });
  }

  function decorateRow(li, meta) {
    if (meta && meta.key) allMetaMap.set(meta.key, meta);
    const labelSpan = li.querySelector('.menu-label');
    if (labelSpan) {
      const disabledNote = meta.is_disabled ? ' <small style="color:#94a3b8">(Modul aus)</small>' : '';
      let badgeHtml = '';
      if (meta.is_custom) {
        const badgeBg = meta.is_external ? '#dbeafe' : '#dcfce7';
        const badgeCol = meta.is_external ? '#1e40af' : '#166534';
        const badgeTxt = meta.is_external ? '🌐 Extern' : '🔗 Intern';
        badgeHtml = `<span style="padding:1px 7px;border-radius:999px;font-size:11px;font-weight:700;background:${badgeBg};color:${badgeCol};">${badgeTxt}</span>`;
      } else if (meta.is_plugin) {
        badgeHtml = `<span style="padding:1px 7px;border-radius:999px;font-size:11px;font-weight:700;background:#ede9fe;color:#6d28d9;">🧩 Modul</span>`;
      }
      const pathTxt = meta.target_url ? `<small style="color:#64748b;font-family:monospace;font-weight:400;">${esc(meta.target_url)}</small>` : '';
      labelSpan.style.cssText = 'display:flex;align-items:center;gap:8px;flex-wrap:wrap;';
      labelSpan.innerHTML = `<strong>${esc(meta.label)}</strong>${badgeHtml}${pathTxt}${disabledNote}`;
    }

    let editBtn = li.querySelector('[data-cm-edit]');
    if (!editBtn) {
      editBtn = document.createElement('button');
      editBtn.type = 'button';
      editBtn.setAttribute('data-cm-edit', meta.key);
      editBtn.title = 'Name & Permalink bearbeiten';
      editBtn.textContent = '✏️';
      editBtn.style.cssText = 'background:#e0f2fe;color:#0369a1;border:1px solid #bae6fd;padding:4px 8px;border-radius:6px;cursor:pointer;';
      const upBtn = li.querySelector('[data-menu-move="up"]');
      if (upBtn) li.insertBefore(editBtn, upBtn);
      else li.appendChild(editBtn);
    }
    editBtn.onclick = ev => {
      ev.stopPropagation();
      openEditModal(allMetaMap.get(meta.key) || meta);
    };

    let toFooterBtn = li.querySelector('[data-cm-to-footer]');
    if (!toFooterBtn) {
      toFooterBtn = document.createElement('button');
      toFooterBtn.type = 'button';
      toFooterBtn.setAttribute('data-cm-to-footer', meta.key);
      toFooterBtn.title = 'In Footer übernehmen';
      toFooterBtn.textContent = '→ Footer';
      toFooterBtn.style.cssText = 'background:#f1f5f9;color:#0f172a;border:1px solid #cbd5e1;padding:4px 8px;border-radius:6px;font-size:11.5px;font-weight:700;cursor:pointer;';
      li.appendChild(toFooterBtn);
    }
    toFooterBtn.onclick = async ev => {
      ev.stopPropagation();
      await addKeyToFooter(meta.key);
    };

    let delBtn = li.querySelector('[data-cm-del]');
    if (!delBtn) {
      delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.setAttribute('data-cm-del', meta.key);
      delBtn.title = 'Menüpunkt löschen / ausblenden';
      delBtn.textContent = '🗑';
      delBtn.style.cssText = 'background:#fee2e2;color:#dc2626;border:1px solid #fecaca;padding:4px 8px;border-radius:6px;cursor:pointer;';
      li.appendChild(delBtn);
    }
    delBtn.onclick = async ev => {
      ev.stopPropagation();
      if (!confirm(`Menüpunkt „${meta.label}“ aus dem Hauptmenü entfernen?`)) return;
      if (meta.is_custom && meta.id) {
        const fd = new FormData();
        fd.append('item_id', String(meta.id));
        const r = await fetch(`/api/artist-custom-menu/${encodeURIComponent(artistId)}/delete`, {
          method: 'POST',
          body: fd,
          credentials: 'same-origin',
        });
        if (r.ok) {
          li.remove();
          footerList.querySelector(`li[data-footer-key="${meta.key}"]`)?.remove();
          refreshArrows();
          await saveCombinedOrder();
          await saveFooterOrder();
        }
      } else {
        const fd = new FormData();
        fd.append('menu_key', meta.key);
        fd.append('hidden', '1');
        const r = await fetch(`/api/artist-custom-menu/${encodeURIComponent(artistId)}/hide-item`, {
          method: 'POST',
          body: fd,
          credentials: 'same-origin',
        });
        if (r.ok) {
          hiddenKeysSet.add(meta.key);
          applyHiddenState();
          await saveCombinedOrder();
        }
      }
    };

    bindMainDragEvents(li);
  }

  function buildPluginLi(pm) {
    const li = document.createElement('li');
    li.setAttribute('draggable', 'true');
    li.dataset.menuKey = pm.key;
    li.dataset.pluginMenuKey = pm.key;
    li.innerHTML = `
      <span aria-hidden="true" class="menu-grip">⠿</span>
      <span class="menu-label"></span>
      <button type="button" data-menu-move="up" aria-label="${esc(pm.label)} nach oben">↑</button>
      <button type="button" data-menu-move="down" aria-label="${esc(pm.label)} nach unten">↓</button>
    `;
    decorateRow(li, pm);
    return li;
  }

  function buildCustomLi(it) {
    const li = document.createElement('li');
    li.setAttribute('draggable', 'true');
    li.dataset.menuKey = it.key;
    li.dataset.customMenuId = String(it.id);
    li.innerHTML = `
      <span aria-hidden="true" class="menu-grip">⠿</span>
      <span class="menu-label"></span>
      <button type="button" data-menu-move="up" aria-label="${esc(it.label)} nach oben">↑</button>
      <button type="button" data-menu-move="down" aria-label="${esc(it.label)} nach unten">↓</button>
    `;
    decorateRow(li, { ...it, is_custom: true });
    return li;
  }

  function buildFooterLi(key) {
    const meta = allMetaMap.get(key) || { key, label: key, target_url: '/' + key };
    const li = document.createElement('li');
    li.setAttribute('draggable', 'true');
    li.dataset.footerKey = key;
    li.style.cssText = 'display:flex;align-items:center;gap:8px;padding:9px 11px;border:1px solid #cbd5e1;border-radius:8px;background:#fff;cursor:grab;';
    li.innerHTML = `
      <span aria-hidden="true" style="color:#64748b;font-weight:700;">⠿</span>
      <span style="flex:1;min-width:0;display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <strong>${esc(meta.label)}</strong>
        <small style="color:#64748b;font-family:monospace;">${esc(meta.target_url || '')}</small>
      </span>
      <button type="button" data-footer-up title="Nach oben" style="background:#f1f5f9;color:#0f172a;border:1px solid #cbd5e1;padding:3px 7px;border-radius:6px;cursor:pointer;">↑</button>
      <button type="button" data-footer-dn title="Nach unten" style="background:#f1f5f9;color:#0f172a;border:1px solid #cbd5e1;padding:3px 7px;border-radius:6px;cursor:pointer;">↓</button>
      <button type="button" data-footer-rm title="Aus Footer entfernen" style="background:#fee2e2;color:#dc2626;border:1px solid #fecaca;padding:3px 7px;border-radius:6px;cursor:pointer;">✕</button>
    `;
    li.addEventListener('dragstart', ev => {
      draggedKey = key;
      draggedDom = li;
      draggedFromFooter = true;
      li.style.opacity = '0.5';
      try {
        ev.dataTransfer.effectAllowed = 'move';
        ev.dataTransfer.setData('text/plain', 'footer:' + key);
      } catch (_) {}
    });
    li.addEventListener('dragend', () => {
      li.style.opacity = '1';
      draggedKey = '';
      draggedDom = null;
      draggedFromFooter = false;
      if (footerBox) {
        footerBox.style.borderColor = '#cbd5e1';
        footerBox.style.background = '#f8fafc';
      }
    });
    li.querySelector('[data-footer-up]')?.addEventListener('click', async () => {
      if (li.previousElementSibling) {
        footerList.insertBefore(li, li.previousElementSibling);
        await saveFooterOrder();
      }
    });
    li.querySelector('[data-footer-dn]')?.addEventListener('click', async () => {
      if (li.nextElementSibling) {
        footerList.insertBefore(li, li.nextElementSibling.nextSibling);
        await saveFooterOrder();
      }
    });
    li.querySelector('[data-footer-rm]')?.addEventListener('click', async () => {
      li.remove();
      await saveFooterOrder();
    });
    return li;
  }

  function renderFooterList(footerKeys) {
    footerList.innerHTML = '';
    const seen = new Set();
    (footerKeys || []).forEach(k => {
      if (!k || seen.has(k)) return;
      seen.add(k);
      footerList.appendChild(buildFooterLi(k));
    });
  }

  async function addKeyToFooter(key, beforeEl = null) {
    if (!key) return;
    if (!footerList.querySelector(`li[data-footer-key="${key}"]`)) {
      const newFooterLi = buildFooterLi(key);
      if (beforeEl) footerList.insertBefore(newFooterLi, beforeEl);
      else footerList.appendChild(newFooterLi);
    }
    await saveFooterOrder();
  }

  async function saveCombinedOrder() {
    try {
      const allKeys = Array.from(menuList.querySelectorAll('li[data-menu-key]')).map(el => el.dataset.menuKey);
      const fd = new FormData();
      fd.append('full_order', allKeys.join(','));
      await fetch(`/api/artist-custom-menu/${encodeURIComponent(artistId)}/order`, {
        method: 'POST',
        body: fd,
        credentials: 'same-origin',
      });
      if (orderInput) {
        orderInput.value = allKeys.filter(k => stdKeys.has(k)).join(',');
      }
    } catch (_) {}
  }

  async function saveFooterOrder() {
    try {
      const fKeys = Array.from(footerList.querySelectorAll('li[data-footer-key]')).map(el => el.dataset.footerKey);
      const fd = new FormData();
      fd.append('footer_order', fKeys.join(','));
      await fetch(`/api/artist-custom-menu/${encodeURIComponent(artistId)}/footer-order`, {
        method: 'POST',
        body: fd,
        credentials: 'same-origin',
      });
    } catch (_) {}
  }

  const dropTargets = [footerBox, footerList].filter(Boolean);
  dropTargets.forEach(zone => {
    zone.addEventListener('dragenter', ev => {
      ev.preventDefault();
      if (footerBox) {
        footerBox.style.borderColor = '#2563eb';
        footerBox.style.background = '#eff6ff';
      }
    });
    zone.addEventListener('dragover', ev => {
      ev.preventDefault();
      try { ev.dataTransfer.dropEffect = 'move'; } catch (_) {}
      if (footerBox) {
        footerBox.style.borderColor = '#2563eb';
        footerBox.style.background = '#eff6ff';
      }
      if (draggedFromFooter && draggedDom) {
        const after = Array.from(footerList.querySelectorAll('li[data-footer-key]')).find(row => {
          if (row === draggedDom) return false;
          const rect = row.getBoundingClientRect();
          return ev.clientY < rect.top + rect.height / 2;
        });
        if (after) footerList.insertBefore(draggedDom, after);
        else footerList.appendChild(draggedDom);
      }
    });
    zone.addEventListener('drop', async ev => {
      ev.preventDefault();
      ev.stopPropagation();
      if (footerBox) {
        footerBox.style.borderColor = '#cbd5e1';
        footerBox.style.background = '#f8fafc';
      }
      let rawDt = '';
      try { rawDt = ev.dataTransfer.getData('text/plain') || ''; } catch (_) {}
      const key = draggedKey || (rawDt.startsWith('footer:') ? rawDt.slice(7) : rawDt);
      if (!key) return;
      if (draggedFromFooter) {
        await saveFooterOrder();
      } else {
        const after = Array.from(footerList.querySelectorAll('li[data-footer-key]')).find(row => {
          const rect = row.getBoundingClientRect();
          return ev.clientY < rect.top + rect.height / 2;
        });
        await addKeyToFooter(key, after || null);
      }
      draggedKey = '';
      draggedDom = null;
      draggedFromFooter = false;
    });
  });

  async function loadAndMountItems() {
    const r = await fetch(`/api/artist-custom-menu/${encodeURIComponent(artistId)}/items`, {
      cache: 'no-store',
      credentials: 'same-origin',
    });
    if (!r.ok) return;
    const d = await r.json();
    const stdMeta = d.standard_items || {};
    const items = d.items || [];
    const pluginMods = d.plugin_modules || [];
    const fullOrder = d.full_order || [];
    const footerOrder = (d.footer_order && d.footer_order.length) ? d.footer_order : ['impressum'];
    hiddenKeysSet = new Set(d.hidden_keys || []);

    allMetaMap.clear();
    Array.from(menuList.querySelectorAll('li[data-menu-key]')).forEach(li => {
      const k = li.dataset.menuKey;
      const fallbackLbl = (li.querySelector('.menu-label')?.textContent || k).replace(/\(Modul aus\)/g, '').trim();
      const meta = stdMeta[k] || { key: k, label: fallbackLbl, target_url: '/' + k };
      allMetaMap.set(k, meta);
      const isDis = Boolean(li.querySelector('small'));
      decorateRow(li, { ...meta, is_disabled: isDis });
    });

    menuList.querySelectorAll('li[data-custom-menu-id], li[data-plugin-menu-key]').forEach(el => el.remove());
    pluginMods.forEach(pm => {
      allMetaMap.set(pm.key, pm);
      menuList.appendChild(buildPluginLi(pm));
    });
    items.forEach(it => {
      const cMeta = { ...it, is_custom: true };
      allMetaMap.set(it.key, cMeta);
      menuList.appendChild(buildCustomLi(it));
    });

    if (fullOrder.length) {
      const byKey = new Map();
      Array.from(menuList.querySelectorAll('li[data-menu-key]')).forEach(el => byKey.set(el.dataset.menuKey, el));
      fullOrder.forEach(k => {
        const el = byKey.get(k);
        if (el) {
          menuList.appendChild(el);
          byKey.delete(k);
        }
      });
      byKey.forEach(el => menuList.appendChild(el));
    }
    applyHiddenState();
    refreshArrows();
    renderFooterList(footerOrder);
  }

  let submitting = false;
  menuEditor.addEventListener('submit', async ev => {
    if (submitting) return;
    ev.preventDefault();
    submitting = true;
    try {
      await saveCombinedOrder();
      await saveFooterOrder();
    } finally {
      menuEditor.submit();
    }
  });

  document.getElementById('sal-cm-open-btn')?.addEventListener('click', () => {
    msgEl.textContent = '';
    labelInp.value = '';
    urlInp.value = '';
    updateTypeBadge();
    dlg.showModal();
    labelInp.focus();
  });
  document.getElementById('sal-cm-close-btn')?.addEventListener('click', () => dlg.close());
  dlg?.addEventListener('click', ev => { if (ev.target === dlg) dlg.close(); });

  document.getElementById('sal-cm-edit-close-btn')?.addEventListener('click', () => editDlg.close());
  editDlg?.addEventListener('click', ev => { if (ev.target === editDlg) editDlg.close(); });

  form?.addEventListener('submit', async ev => {
    ev.preventDefault();
    msgEl.textContent = '';
    const fd = new FormData();
    fd.append('label', (labelInp.value || '').trim());
    fd.append('target_url', (urlInp.value || '').trim());
    const r = await fetch(`/api/artist-custom-menu/${encodeURIComponent(artistId)}/items`, {
      method: 'POST',
      body: fd,
      credentials: 'same-origin',
    });
    const d = await r.json();
    if (r.ok && d.ok) {
      dlg.close();
      await loadAndMountItems();
      await saveCombinedOrder();
    } else {
      msgEl.style.color = '#dc2626';
      msgEl.textContent = d.detail || 'Konnte nicht gespeichert werden.';
    }
  });

  editForm?.addEventListener('submit', async ev => {
    ev.preventDefault();
    editMsgEl.textContent = '';
    const fd = new FormData();
    fd.append('menu_key', (editKeyInp.value || '').trim());
    fd.append('label', (editLabelInp.value || '').trim());
    fd.append('target_url', (editUrlInp.value || '').trim());
    const r = await fetch(`/api/artist-custom-menu/${encodeURIComponent(artistId)}/update-entry`, {
      method: 'POST',
      body: fd,
      credentials: 'same-origin',
    });
    const d = await r.json();
    if (r.ok && d.ok) {
      editDlg.close();
      await loadAndMountItems();
      await saveFooterOrder();
    } else {
      editMsgEl.style.color = '#dc2626';
      editMsgEl.textContent = d.detail || 'Änderung konnte nicht gespeichert werden.';
    }
  });

  loadAndMountItems();
})();
"""


def get_menu_editor_toolbar_html(artist_id: int) -> str:
    return f"""
    <style>
      .sal-menu-dual-grid{{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(270px,0.85fr);gap:18px;align-items:start;margin-top:12px}}
      .sal-footer-drop-box{{border:2px dashed #cbd5e1;border-radius:12px;padding:14px;background:#f8fafc;min-height:220px}}
      .sal-footer-drop-list{{list-style:none;padding:0;margin:10px 0 0;display:grid;gap:8px;min-height:110px}}
      li.is-dragging{{opacity:.5}}
      @media(max-width:860px){{.sal-menu-dual-grid{{grid-template-columns:1fr}}}}
    </style>
    <div id="sal-cm-toolbar" data-artist-id="{artist_id}" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin:10px 0 14px;">
        <span style="font-size:12.5px;color:#64748b;">Ziehe Menüpunkte per Drag &amp; Drop aus dem <b>Hauptmenü</b> rechts ins <b>Footer-Menü</b>, nutze <b>→ Footer</b> oder <b>🗑</b> zum Entfernen.</span>
        <button type="button" id="sal-cm-open-btn" class="btn-success" style="padding:8px 14px;font-weight:700;">＋ Neuen Menüpunkt anlegen</button>
    </div>
    <div id="sal-hidden-menu-bar" style="display:none;align-items:center;gap:8px;flex-wrap:wrap;margin:0 0 12px;padding:8px 12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;"></div>
    """


def get_menu_editor_modal_html() -> str:
    return """
    <dialog id="sal-cm-modal" style="width:min(480px,94vw);padding:0;border-radius:12px;border:1px solid #cbd5e1;box-shadow:0 20px 50px rgba(15,23,42,.35);">
        <div style="display:flex;justify-content:space-between;align-items:center;padding:12px 16px;background:#0f172a;color:#fff;font-weight:700;">
            <span>＋ Neuen Menüpunkt anlegen</span>
            <button type="button" id="sal-cm-close-btn" style="background:transparent;border:1px solid #475569;color:#fff;padding:3px 9px;">✕</button>
        </div>
        <div style="padding:16px;">
            <form id="sal-cm-form" style="display:flex;flex-direction:column;gap:12px;margin:0;">
                <label style="font-size:12.5px;font-weight:700;">Name im Menü *
                    <input type="text" id="sal-cm-label" maxlength="80" required placeholder="z. B. Tourdaten oder TikTok" style="width:100%;margin-top:4px;">
                </label>
                <label style="font-size:12.5px;font-weight:700;">Ziel-Adresse (<code>/name/</code> oder <code>https://...</code>) *
                    <input type="text" id="sal-cm-url" maxlength="500" required placeholder="/tour/ oder https://example.de" style="width:100%;margin-top:4px;font-family:monospace;">
                </label>
                <div id="sal-cm-type-badge" style="padding:7px 10px;border-radius:8px;font-size:12px;font-weight:700;background:#f1f5f9;color:#475569;">
                    Typ wird automatisch erkannt (/name/ = intern · https:// = extern)
                </div>
                <div id="sal-cm-msg" style="font-size:12px;font-weight:700;"></div>
                <div style="display:flex;justify-content:flex-end;gap:8px;">
                    <button type="submit" class="btn-success">💾 Menüpunkt hinzufügen</button>
                </div>
            </form>
        </div>
    </dialog>

    <dialog id="sal-cm-edit-modal" style="width:min(480px,94vw);padding:0;border-radius:12px;border:1px solid #cbd5e1;box-shadow:0 20px 50px rgba(15,23,42,.35);">
        <div style="display:flex;justify-content:space-between;align-items:center;padding:12px 16px;background:#0f172a;color:#fff;font-weight:700;">
            <span>✏️ Menüpunkt &amp; Permalink bearbeiten</span>
            <button type="button" id="sal-cm-edit-close-btn" style="background:transparent;border:1px solid #475569;color:#fff;padding:3px 9px;">✕</button>
        </div>
        <div style="padding:16px;">
            <form id="sal-cm-edit-form" style="display:flex;flex-direction:column;gap:12px;margin:0;">
                <input type="hidden" id="sal-cm-edit-key">
                <label style="font-size:12.5px;font-weight:700;">Name im Menü &amp; Seitentitel *
                    <input type="text" id="sal-cm-edit-label" maxlength="80" required style="width:100%;margin-top:4px;">
                </label>
                <label id="sal-cm-edit-url-wrap" style="font-size:12.5px;font-weight:700;">Seiten-Permalink / Link *
                    <input type="text" id="sal-cm-edit-url" maxlength="500" style="width:100%;margin-top:4px;font-family:monospace;">
                </label>
                <div id="sal-cm-edit-hint" style="padding:7px 10px;border-radius:8px;font-size:12px;background:#f8fafc;color:#475569;border:1px solid #e2e8f0;"></div>
                <div id="sal-cm-edit-msg" style="font-size:12px;font-weight:700;"></div>
                <div style="display:flex;justify-content:flex-end;gap:8px;">
                    <button type="submit" class="btn-success">💾 Änderungen speichern</button>
                </div>
            </form>
        </div>
    </dialog>
    <script src="/api/artist-custom-menu/ui.js?v=6.0.0" defer></script>
    """


def _normalize_target_url(raw_target: str) -> Tuple[str, bool]:
    val = (raw_target or "").strip()
    if not val:
        raise HTTPException(400, "Bitte eine Ziel-Adresse oder einen internen Pfad (z. B. /name/ oder https://...) angeben.")
    if re.match(r"^https?://", val, flags=re.IGNORECASE):
        parsed = urllib.parse.urlsplit(val)
        if not parsed.netloc:
            raise HTTPException(400, "Ungültige externe URL.")
        return val[:500], True
    if ":" in val.split("/", 1)[0]:
        raise HTTPException(400, "Nur interne Pfade (/name/) oder https://-Adressen sind erlaubt.")
    clean = "/" + val.lstrip("/")
    return clean[:500], False


def _list_custom_items(db, artist_id: int) -> List[dict]:
    ensure_all_extension_tables(db)
    rows = db.execute(
        text(
            "SELECT id, label, target_url, is_external, sort_order "
            "FROM agency_artist_custom_menu_items WHERE artist_id = :aid ORDER BY sort_order ASC, id ASC"
        ),
        {"aid": int(artist_id)},
    ).fetchall()
    return [
        {"id": int(r[0]), "key": f"custom_{int(r[0])}", "label": str(r[1]), "target_url": str(r[2]), "is_external": bool(r[3]), "sort_order": int(r[4] or 0)}
        for r in rows
    ]


def _get_standard_items_meta(db, artist_id: int) -> dict:
    overrides = get_menu_overrides(db, artist_id)
    out = {}
    for k, (default_lbl, default_suffix) in STANDARD_PAGE_MAP.items():
        ov = overrides.get(k, {})
        lbl = ov.get("label") or default_lbl
        if k == "startseite":
            url = "/"
        else:
            slug = ov.get("slug") or k
            url = f"/{slug}/" if k == "news" else f"/{slug}"
        out[k] = {"key": k, "label": lbl, "target_url": url, "is_external": False, "is_standard": True}
    return out


def _get_plugin_mods(db, artist_id: int) -> List[dict]:
    flags = get_extension_flags(db, artist_id)
    overrides = get_menu_overrides(db, artist_id)
    out: List[dict] = []
    if flags["kummerkasten"]:
        ov = overrides.get("kummerkasten", {})
        slug = ov.get("slug") or "kummerkasten"
        out.append({"key": "kummerkasten", "label": ov.get("label") or "Kummerkasten", "target_url": f"/{slug}", "is_external": False, "is_plugin": True})
    if flags["forum"]:
        ov = overrides.get("forum", {})
        slug = ov.get("slug") or "forum"
        out.append({"key": "forum", "label": ov.get("label") or "Forum", "target_url": f"/{slug}", "is_external": False, "is_plugin": True})
    return out


def _get_full_order(db, artist_id: int) -> List[str]:
    ensure_all_extension_tables(db)
    row = db.execute(
        text("SELECT full_order FROM agency_artist_custom_menu_order WHERE artist_id = :aid"),
        {"aid": int(artist_id)},
    ).fetchone()
    if not row or not row[0]:
        return []
    return [k.strip() for k in str(row[0]).split(",") if k.strip()]


def _save_full_order(db, artist_id: int, order_keys: List[str]) -> None:
    ensure_all_extension_tables(db)
    clean_keys = [k for k in dict.fromkeys(order_keys) if re.fullmatch(r"[a-z0-9_]{1,40}", k)]
    db.execute(
        text("""
            INSERT INTO agency_artist_custom_menu_order (artist_id, full_order, updated_at)
            VALUES (:aid, :ord, NOW())
            ON CONFLICT (artist_id) DO UPDATE SET full_order = EXCLUDED.full_order, updated_at = NOW()
        """),
        {"aid": int(artist_id), "ord": ",".join(clean_keys)},
    )
    db.commit()


def _save_footer_order(db, artist_id: int, footer_keys: List[str]) -> None:
    ensure_all_extension_tables(db)
    clean_keys = [k for k in dict.fromkeys(footer_keys) if re.fullmatch(r"[a-z0-9_]{1,40}", k)]
    db.execute(
        text("""
            INSERT INTO agency_artist_footer_menu (artist_id, footer_order, updated_at)
            VALUES (:aid, :ord, NOW())
            ON CONFLICT (artist_id) DO UPDATE SET footer_order = EXCLUDED.footer_order, updated_at = NOW()
        """),
        {"aid": int(artist_id), "ord": ",".join(clean_keys)},
    )
    db.commit()


def register_custom_menu_routes(app, get_db, website_manager) -> None:
    @app.get("/api/artist-custom-menu/ui.js")
    def ext_cm_ui_js():
        return HTMLResponse(content=CUSTOM_MENU_UI_JS, media_type="application/javascript; charset=utf-8", headers={"Cache-Control": "no-cache"})

    @app.get("/api/artist-custom-menu/{artist_id}/items")
    def ext_cm_list(artist_id: int, db=Depends(get_db), user=Depends(website_manager)):
        return JSONResponse(
            {
                "ok": True,
                "standard_items": _get_standard_items_meta(db, artist_id),
                "items": _list_custom_items(db, artist_id),
                "plugin_modules": _get_plugin_mods(db, artist_id),
                "full_order": _get_full_order(db, artist_id),
                "footer_order": get_footer_menu_keys(db, artist_id),
                "hidden_keys": get_hidden_menu_keys(db, artist_id),
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/artist-custom-menu/{artist_id}/hide-item")
    def ext_cm_hide_item(artist_id: int, menu_key: str = Form(...), hidden: str = Form("1"), db=Depends(get_db), user=Depends(website_manager)):
        ensure_all_extension_tables(db)
        key = (menu_key or "").strip()
        if not re.fullmatch(r"[a-z0-9_]{1,40}", key):
            raise HTTPException(400, "Ungültiger Menüpunkt.")
        want_hide = hidden.strip().lower() in ("1", "true", "yes", "on")
        if want_hide:
            db.execute(
                text(
                    "INSERT INTO agency_artist_hidden_menu_items (artist_id, menu_key) "
                    "VALUES (:aid, :mk) ON CONFLICT (artist_id, menu_key) DO NOTHING"
                ),
                {"aid": int(artist_id), "mk": key},
            )
        else:
            db.execute(
                text("DELETE FROM agency_artist_hidden_menu_items WHERE artist_id = :aid AND menu_key = :mk"),
                {"aid": int(artist_id), "mk": key},
            )
        db.commit()
        return JSONResponse({"ok": True, "hidden_keys": get_hidden_menu_keys(db, artist_id)})

    @app.post("/api/artist-custom-menu/{artist_id}/items")
    def ext_cm_add(artist_id: int, label: str = Form(...), target_url: str = Form(...), db=Depends(get_db), user=Depends(website_manager)):
        clean_label = label.strip()[:80]
        if not clean_label:
            raise HTTPException(400, "Bitte einen Namen für den Menüpunkt eingeben.")
        norm_url, is_ext = _normalize_target_url(target_url)
        ensure_all_extension_tables(db)
        max_row = db.execute(
            text("SELECT COALESCE(MAX(sort_order), 0) FROM agency_artist_custom_menu_items WHERE artist_id = :aid"),
            {"aid": int(artist_id)},
        ).fetchone()
        next_order = int(max_row[0] if max_row else 0) + 1
        db.execute(
            text("INSERT INTO agency_artist_custom_menu_items (artist_id, label, target_url, is_external, sort_order) VALUES (:aid, :lbl, :url, :ext, :ord)"),
            {"aid": int(artist_id), "lbl": clean_label, "url": norm_url, "ext": is_ext, "ord": next_order},
        )
        db.commit()
        return JSONResponse({
            "ok": True,
            "standard_items": _get_standard_items_meta(db, artist_id),
            "items": _list_custom_items(db, artist_id),
            "plugin_modules": _get_plugin_mods(db, artist_id),
            "full_order": _get_full_order(db, artist_id),
            "footer_order": get_footer_menu_keys(db, artist_id),
            "hidden_keys": get_hidden_menu_keys(db, artist_id),
        })

    @app.post("/api/artist-custom-menu/{artist_id}/update-entry")
    def ext_cm_update_entry(
        artist_id: int,
        menu_key: str = Form(...),
        label: str = Form(...),
        target_url: str = Form(""),
        db=Depends(get_db),
        user=Depends(website_manager),
    ):
        ensure_all_extension_tables(db)
        key = (menu_key or "").strip()
        clean_label = (label or "").strip()[:80]
        if not clean_label:
            raise HTTPException(400, "Bitte einen Namen für den Menüpunkt eingeben.")

        if key.startswith("custom_") and key[7:].isdigit():
            item_id = int(key[7:])
            norm_url, is_ext = _normalize_target_url(target_url)
            db.execute(
                text(
                    "UPDATE agency_artist_custom_menu_items SET label = :lbl, target_url = :url, is_external = :ext "
                    "WHERE id = :id AND artist_id = :aid"
                ),
                {"lbl": clean_label, "url": norm_url, "ext": is_ext, "id": item_id, "aid": int(artist_id)},
            )
            db.commit()
            return JSONResponse({"ok": True})

        if key not in STANDARD_PAGE_MAP and key not in ("kummerkasten", "forum"):
            raise HTTPException(400, "Unbekannter Menüpunkt.")

        if key == "startseite":
            new_slug = ""
        else:
            new_slug = normalize_menu_slug(target_url)
            if not new_slug:
                raise HTTPException(400, "Bitte einen gültigen Seiten-Permalink eingeben (z. B. /ueber-mich).")
            if new_slug in RESERVED_SLUGS:
                raise HTTPException(400, f"Der Permalink '/{new_slug}' ist für das System reserviert.")
            existing_ov = get_menu_overrides(db, artist_id)
            for other_k in [*STANDARD_PAGE_MAP.keys(), "kummerkasten", "forum"]:
                if other_k == key or other_k == "startseite":
                    continue
                other_eff = existing_ov.get(other_k, {}).get("slug") or other_k
                if other_eff == new_slug:
                    raise HTTPException(409, f"Der Permalink '/{new_slug}' wird bereits von einem anderen Menüpunkt verwendet.")

        db.execute(
            text("""
                INSERT INTO agency_artist_menu_overrides (artist_id, menu_key, custom_label, custom_slug, updated_at)
                VALUES (:aid, :mk, :lbl, :slug, NOW())
                ON CONFLICT (artist_id, menu_key) DO UPDATE SET
                    custom_label = EXCLUDED.custom_label,
                    custom_slug = EXCLUDED.custom_slug,
                    updated_at = NOW()
            """),
            {"aid": int(artist_id), "mk": key, "lbl": clean_label, "slug": new_slug},
        )
        db.commit()
        return JSONResponse({"ok": True})

    @app.post("/api/artist-custom-menu/{artist_id}/order")
    def ext_cm_save_order(artist_id: int, full_order: str = Form(""), db=Depends(get_db), user=Depends(website_manager)):
        keys = [k.strip() for k in full_order.split(",") if k.strip()]
        _save_full_order(db, artist_id, keys)
        return JSONResponse({"ok": True})

    @app.post("/api/artist-custom-menu/{artist_id}/footer-order")
    def ext_cm_save_footer_order(artist_id: int, footer_order: str = Form(""), db=Depends(get_db), user=Depends(website_manager)):
        keys = [k.strip() for k in footer_order.split(",") if k.strip()]
        _save_footer_order(db, artist_id, keys)
        return JSONResponse({"ok": True})

    @app.post("/api/artist-custom-menu/{artist_id}/delete")
    def ext_cm_delete(artist_id: int, item_id: int = Form(...), db=Depends(get_db), user=Depends(website_manager)):
        db.execute(
            text("DELETE FROM agency_artist_custom_menu_items WHERE id = :id AND artist_id = :aid"),
            {"id": int(item_id), "aid": int(artist_id)},
        )
        cur_order = [k for k in _get_full_order(db, artist_id) if k != f"custom_{int(item_id)}"]
        _save_full_order(db, artist_id, cur_order)
        cur_footer = [k for k in get_footer_menu_keys(db, artist_id) if k != f"custom_{int(item_id)}"]
        _save_footer_order(db, artist_id, cur_footer)
        db.commit()
        return JSONResponse({
            "ok": True,
            "standard_items": _get_standard_items_meta(db, artist_id),
            "items": _list_custom_items(db, artist_id),
            "plugin_modules": _get_plugin_mods(db, artist_id),
            "full_order": cur_order,
            "footer_order": cur_footer,
            "hidden_keys": get_hidden_menu_keys(db, artist_id),
        })
