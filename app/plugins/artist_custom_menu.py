"""SAL Agency Plugin: Künstler Custom-Menü v3.0.0 — Zentrales DB-gesteuertes Menü für alle Seiten & Plugins."""
import html
import re
import urllib.parse
from typing import Dict, List, Optional, Tuple

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import text

PLUGIN_NAME = "Künstler Custom-Menü (Zentrales DB-Menü)"
PLUGIN_VERSION = "3.0.0"
PLUGIN_DESCRIPTION = (
    "Lädt das gesamte Künstler-Website-Menü zentral aus der Datenbank (Standard-Module, Kummerkasten, Forum "
    "und eigene interne/externe Links), macht alle Punkte direkt unter 'Menü verwalten' sortierbar und "
    "sorgt auf jeder einzelnen Seite (inkl. News, Forum, Kummerkasten) für eine 100 % einheitliche Navigation."
)
PLUGIN_NAV = None
PLUGIN_ADMIN = None
PLUGIN_META = {
    "id": "artist_custom_menu",
    "name": PLUGIN_NAME,
    "version": PLUGIN_VERSION,
    "author": "SAL Agency",
    "description": PLUGIN_DESCRIPTION,
    "nav_tab": None,
    "admin_sec": None,
    "route_prefixes": ("/api/artist-custom-menu",),
}

STANDARD_PAGES = [
    ("startseite", "Startseite", ""),
    ("news", "News", "/news"),
    ("geschichte", "Meine Geschichte", "/geschichte"),
    ("fotos", "Fotos", "/fotos"),
    ("musik", "Musik", "/musik"),
    ("videos", "Videos", "/videos"),
    ("shop", "Shop", "/shop"),
    ("kontakt", "Kontakt", "/kontakt"),
]
STANDARD_PAGE_MAP = {k: (lbl, suffix) for k, lbl, suffix in STANDARD_PAGES}

router = APIRouter()


def _safe_rollback(db) -> None:
    try:
        db.rollback()
    except Exception:
        pass


def ensure_custom_menu_tables(db) -> None:
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_artist_custom_menu_items (
            id SERIAL PRIMARY KEY,
            artist_id INTEGER NOT NULL,
            label VARCHAR(80) NOT NULL,
            target_url VARCHAR(500) NOT NULL,
            is_external BOOLEAN NOT NULL DEFAULT FALSE,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT NOW()
        );
    """))
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS agency_artist_custom_menu_order (
            artist_id INTEGER PRIMARY KEY,
            full_order TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMP DEFAULT NOW()
        );
    """))
    db.commit()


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
    ensure_custom_menu_tables(db)
    rows = db.execute(
        text(
            "SELECT id, label, target_url, is_external, sort_order "
            "FROM agency_artist_custom_menu_items "
            "WHERE artist_id = :aid ORDER BY sort_order ASC, id ASC"
        ),
        {"aid": int(artist_id)},
    ).fetchall()
    return [
        {
            "id": int(r[0]),
            "key": f"custom_{int(r[0])}",
            "label": str(r[1]),
            "target_url": str(r[2]),
            "is_external": bool(r[3]),
            "sort_order": int(r[4] or 0),
        }
        for r in rows
    ]


def _get_active_plugin_modules(db, artist_id: int) -> List[dict]:
    """Liest aktive Website-Plugins (Kummerkasten, Forum) direkt aus der DB."""
    mods: List[dict] = []
    # 1. Kummerkasten
    try:
        row = db.execute(
            text("SELECT enabled FROM agency_kummerkasten_settings WHERE artist_id = :aid LIMIT 1"),
            {"aid": int(artist_id)},
        ).fetchone()
        if row and bool(row[0]):
            mods.append({
                "key": "kummerkasten",
                "label": "Kummerkasten",
                "target_url": "/kummerkasten",
                "is_external": False,
                "is_plugin": True,
            })
    except Exception:
        _safe_rollback(db)

    # 2. Mini-Forum
    try:
        row = db.execute(
            text("SELECT enabled FROM agency_forum_settings WHERE artist_id = :aid LIMIT 1"),
            {"aid": int(artist_id)},
        ).fetchone()
        if row and bool(row[0]):
            mods.append({
                "key": "forum",
                "label": "Forum",
                "target_url": "/forum",
                "is_external": False,
                "is_plugin": True,
            })
    except Exception:
        _safe_rollback(db)

    return mods


def _get_news_pro_enabled_and_title(db, artist_id: int) -> Tuple[bool, str]:
    try:
        row = db.execute(
            text("SELECT enabled, blog_title FROM agency_newspro_settings WHERE artist_id = :aid LIMIT 1"),
            {"aid": int(artist_id)},
        ).fetchone()
        if row and bool(row[0]):
            return True, str(row[1] or "News").strip() or "News"
    except Exception:
        _safe_rollback(db)
    return False, "News"


def _get_enabled_standard_modules(db, artist_id: int) -> List[str]:
    enabled: List[str] = []
    try:
        row = db.execute(
            text("SELECT enabled_modules FROM agency_artist_website_modules WHERE artist_id = :aid LIMIT 1"),
            {"aid": int(artist_id)},
        ).fetchone()
        if row and row[0]:
            enabled = [m.strip() for m in str(row[0]).split(",") if m.strip() in STANDARD_PAGE_MAP]
    except Exception:
        _safe_rollback(db)
    if not enabled:
        enabled = [k for k, _, _ in STANDARD_PAGES]
    if "startseite" not in enabled:
        enabled.insert(0, "startseite")
    # Wenn News Pro aktiv ist, sicherstellen, dass 'news' im Menü verfügbar ist
    np_on, _ = _get_news_pro_enabled_and_title(db, artist_id)
    if np_on and "news" not in enabled:
        enabled.append("news")
    return enabled


def _get_standard_menu_order(db, artist_id: int) -> List[str]:
    try:
        row = db.execute(
            text("SELECT page_order FROM agency_artist_website_menus WHERE artist_id = :aid LIMIT 1"),
            {"aid": int(artist_id)},
        ).fetchone()
        if row and row[0]:
            keys = [k.strip() for k in str(row[0]).split(",") if k.strip() in STANDARD_PAGE_MAP]
            for k, _, _ in STANDARD_PAGES:
                if k not in keys:
                    keys.append(k)
            return keys
    except Exception:
        _safe_rollback(db)
    return [k for k, _, _ in STANDARD_PAGES]


def _get_full_order(db, artist_id: int) -> List[str]:
    ensure_custom_menu_tables(db)
    row = db.execute(
        text("SELECT full_order FROM agency_artist_custom_menu_order WHERE artist_id = :aid"),
        {"aid": int(artist_id)},
    ).fetchone()
    if not row or not row[0]:
        return []
    return [k.strip() for k in str(row[0]).split(",") if k.strip()]


def _save_full_order(db, artist_id: int, order_keys: List[str]) -> None:
    ensure_custom_menu_tables(db)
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


def _build_unified_public_menu(db, artist_id: int, root: str, current_rel_path: str) -> str:
    """Erstellt die komplette <nav aria-label="Website"> Navigation 100 % aus der DB."""
    enabled_std = set(_get_enabled_standard_modules(db, artist_id))
    std_order = _get_standard_menu_order(db, artist_id)
    plugin_mods = _get_active_plugin_modules(db, artist_id)
    custom_items = _list_custom_items(db, artist_id)
    full_order = _get_full_order(db, artist_id)
    np_on, _ = _get_news_pro_enabled_and_title(db, artist_id)

    entries_by_key: Dict[str, dict] = {}
    for k in std_order:
        if k not in enabled_std:
            continue
        lbl, suffix = STANDARD_PAGE_MAP[k]
        if k == "news" and np_on:
            suffix = "/news/"
        entries_by_key[k] = {
            "key": k,
            "label": lbl,
            "href": (f"{root}{suffix}" if suffix else (root or "/")),
            "match_path": (suffix or "/").rstrip("/") or "/",
            "is_external": False,
        }

    for pm in plugin_mods:
        entries_by_key[pm["key"]] = {
            "key": pm["key"],
            "label": pm["label"],
            "href": f"{root}{pm['target_url']}",
            "match_path": pm["target_url"].rstrip("/") or "/",
            "is_external": False,
        }

    for it in custom_items:
        entries_by_key[it["key"]] = {
            "key": it["key"],
            "label": it["label"],
            "href": it["target_url"] if it["is_external"] else f"{root}{it['target_url']}",
            "match_path": "" if it["is_external"] else (it["target_url"].rstrip("/") or "/"),
            "is_external": bool(it["is_external"]),
        }

    # Reihenfolge anwenden: zuerst gespeicherte full_order, dann übrige Standard-Keys, dann Plugins, dann Custom
    final_keys: List[str] = []
    seen = set()
    for k in full_order:
        if k in entries_by_key and k not in seen:
            final_keys.append(k)
            seen.add(k)
    for k in std_order:
        if k in entries_by_key and k not in seen:
            final_keys.append(k)
            seen.add(k)
    for pm in plugin_mods:
        if pm["key"] in entries_by_key and pm["key"] not in seen:
            final_keys.append(pm["key"])
            seen.add(pm["key"])
    for it in custom_items:
        if it["key"] in entries_by_key and it["key"] not in seen:
            final_keys.append(it["key"])
            seen.add(it["key"])

    norm_cur = (current_rel_path or "/").rstrip("/") or "/"
    links_html: List[str] = []
    for k in final_keys:
        e = entries_by_key[k]
        lbl = html.escape(e["label"])
        href = html.escape(e["href"], quote=True)
        if e["is_external"]:
            links_html.append(f'<a href="{href}" target="_blank" rel="noopener noreferrer">{lbl}</a>')
        else:
            mp = e["match_path"]
            if mp == "/":
                is_act = (norm_cur == "/")
            else:
                is_act = (norm_cur == mp) or norm_cur.startswith(mp + "/")
            act_attr = ' aria-current="page"' if is_act else ""
            links_html.append(f'<a href="{href}"{act_attr}>{lbl}</a>')

    return "".join(links_html)


def _user_can_manage_artist(db, user, artist_id: int) -> bool:
    if not user:
        return False
    if getattr(user, "role", "") == "admin":
        return True
    try:
        row = db.execute(
            text("SELECT 1 FROM agency_artist_managers WHERE user_id = :uid AND artist_id = :aid LIMIT 1"),
            {"uid": int(user.id), "aid": int(artist_id)},
        ).fetchone()
        return bool(row)
    except Exception:
        _safe_rollback(db)
        return False


def _get_artist_by_slug(db, slug: str) -> Optional[dict]:
    try:
        row = db.execute(
            text(
                "SELECT a.id, a.name, w.slug "
                "FROM agency_artist_websites w "
                "JOIN agency_artists a ON a.id = w.artist_id "
                "WHERE lower(w.slug) = lower(:slug) AND w.published = TRUE LIMIT 1"
            ),
            {"slug": slug.strip()},
        ).fetchone()
        if not row:
            return None
        return {"id": int(row[0]), "name": str(row[1] or ""), "slug": str(row[2] or "")}
    except Exception:
        _safe_rollback(db)
        return None


CUSTOM_MENU_UI_JS = r"""(() => {
  if (window.__salCustomMenuUiV3Loaded) return;
  window.__salCustomMenuUiV3Loaded = true;

  const menuEditor = document.querySelector('[data-menu-editor]');
  const menuList = menuEditor ? menuEditor.querySelector('[data-menu-list]') : null;
  const orderInput = menuEditor ? menuEditor.querySelector('input[name="order"]') : null;
  const toolbar = document.getElementById('sal-cm-toolbar');
  if (!menuEditor || !menuList || !toolbar) return;

  const artistId = toolbar.dataset.artistId;
  const dlg = document.getElementById('sal-cm-modal');
  const form = document.getElementById('sal-cm-form');
  const labelInp = document.getElementById('sal-cm-label');
  const urlInp = document.getElementById('sal-cm-url');
  const typeBadge = document.getElementById('sal-cm-type-badge');
  const msgEl = document.getElementById('sal-cm-msg');
  const stdKeys = new Set(['startseite', 'news', 'geschichte', 'fotos', 'musik', 'videos', 'shop', 'kontakt']);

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

  function buildPluginLi(pm) {
    const li = document.createElement('li');
    li.setAttribute('draggable', 'true');
    li.dataset.menuKey = pm.key;
    li.dataset.pluginMenuKey = pm.key;
    li.innerHTML = `
      <span aria-hidden="true" class="menu-grip">⠿</span>
      <span class="menu-label" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <strong>${esc(pm.label)}</strong>
        <span style="padding:1px 7px;border-radius:999px;font-size:11px;font-weight:700;background:#ede9fe;color:#6d28d9;">🧩 Modul</span>
        <small style="color:#64748b;font-family:monospace;font-weight:400;">${esc(pm.target_url)}</small>
      </span>
      <button type="button" data-menu-move="up" aria-label="${esc(pm.label)} nach oben">↑</button>
      <button type="button" data-menu-move="down" aria-label="${esc(pm.label)} nach unten">↓</button>
    `;
    return li;
  }

  function buildCustomLi(it) {
    const li = document.createElement('li');
    li.setAttribute('draggable', 'true');
    li.dataset.menuKey = it.key;
    li.dataset.customMenuId = String(it.id);
    const badgeBg = it.is_external ? '#dbeafe' : '#dcfce7';
    const badgeCol = it.is_external ? '#1e40af' : '#166534';
    const badgeTxt = it.is_external ? '🌐 Extern' : '🔗 Intern';
    li.innerHTML = `
      <span aria-hidden="true" class="menu-grip">⠿</span>
      <span class="menu-label" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <strong>${esc(it.label)}</strong>
        <span style="padding:1px 7px;border-radius:999px;font-size:11px;font-weight:700;background:${badgeBg};color:${badgeCol};">${badgeTxt}</span>
        <small style="color:#64748b;font-family:monospace;font-weight:400;">${esc(it.target_url)}</small>
      </span>
      <button type="button" data-menu-move="up" aria-label="${esc(it.label)} nach oben">↑</button>
      <button type="button" data-menu-move="down" aria-label="${esc(it.label)} nach unten">↓</button>
      <button type="button" data-cm-del="${it.id}" title="Menüpunkt löschen" style="background:#fee2e2;color:#dc2626;border:1px solid #fecaca;padding:4px 8px;border-radius:6px;cursor:pointer;">🗑</button>
    `;
    li.querySelector('[data-cm-del]')?.addEventListener('click', async ev => {
      ev.stopPropagation();
      if (!confirm(`Menüpunkt „${it.label}“ wirklich löschen?`)) return;
      const fd = new FormData();
      fd.append('item_id', String(it.id));
      const r = await fetch(`/api/artist-custom-menu/${encodeURIComponent(artistId)}/delete`, {
        method: 'POST',
        body: fd,
        credentials: 'same-origin',
      });
      if (r.ok) {
        li.remove();
        refreshArrows();
        await saveCombinedOrder();
      }
    });
    return li;
  }

  async function saveCombinedOrder() {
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
  }

  async function loadAndMountItems() {
    const r = await fetch(`/api/artist-custom-menu/${encodeURIComponent(artistId)}/items`, {
      cache: 'no-store',
      credentials: 'same-origin',
    });
    if (!r.ok) return;
    const d = await r.json();
    const items = d.items || [];
    const pluginMods = d.plugin_modules || [];
    const fullOrder = d.full_order || [];

    menuList.querySelectorAll('li[data-custom-menu-id], li[data-plugin-menu-key]').forEach(el => el.remove());
    pluginMods.forEach(pm => {
      menuList.appendChild(buildPluginLi(pm));
    });
    items.forEach(it => {
      menuList.appendChild(buildCustomLi(it));
    });

    if (fullOrder.length) {
      const byKey = new Map();
      Array.from(menuList.querySelectorAll('li[data-menu-key]')).forEach(el => {
        byKey.set(el.dataset.menuKey, el);
      });
      fullOrder.forEach(k => {
        const el = byKey.get(k);
        if (el) {
          menuList.appendChild(el);
          byKey.delete(k);
        }
      });
      byKey.forEach(el => menuList.appendChild(el));
    }
    refreshArrows();
  }

  let submitting = false;
  menuEditor.addEventListener('submit', async ev => {
    if (submitting) return;
    ev.preventDefault();
    submitting = true;
    try {
      await saveCombinedOrder();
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

  loadAndMountItems();
})();
"""


def _patch_menu_editor_html(body_txt: str, artist_id: int) -> str:
    if 'id="sal-cm-toolbar"' in body_txt or 'data-menu-editor' not in body_txt:
        return body_txt

    toolbar_html = f"""
    <div id="sal-cm-toolbar" data-artist-id="{artist_id}" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin:10px 0 14px;max-width:740px;">
        <span style="font-size:12.5px;color:#64748b;">Aktive Module (z. B. Kummerkasten, Forum) und eigene Links erscheinen direkt in der Sortierliste.</span>
        <button type="button" id="sal-cm-open-btn" class="btn-success" style="padding:8px 14px;font-weight:700;">＋ Neuen Menüpunkt anlegen</button>
    </div>
    """

    modal_html = """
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
    <script src="/api/artist-custom-menu/ui.js?v=3.0.0" defer></script>
    """

    body_txt = re.sub(
        r'(<form\s+method="post"\s+action="/agency/artists/\d+/website/menue"[^>]*data-menu-editor[^>]*>)',
        lambda m: toolbar_html + m.group(1),
        body_txt,
        count=1,
    )
    anchor = '<script src="/artist-website/ui.js" defer></script>'
    if anchor in body_txt:
        return body_txt.replace(anchor, anchor + modal_html, 1)
    if "</body>" in body_txt:
        return body_txt.replace("</body>", modal_html + "</body>", 1)
    return body_txt + modal_html


def _replace_public_nav_from_db(body_txt: str, db, artist: dict, root: str, rel_path: str) -> str:
    if '<nav aria-label="Website"' not in body_txt:
        return body_txt
    nav_inner_html = _build_unified_public_menu(db, artist["id"], root, rel_path)
    return re.sub(
        r'(<nav\s+aria-label="Website"[^>]*>)(.*?)(</nav>)',
        lambda m: m.group(1) + nav_inner_html + m.group(3),
        body_txt,
        count=1,
        flags=re.DOTALL,
    )


class _UnifiedArtistMenuMiddleware:
    """ASGI-Middleware: ersetzt die Navigation auf ALLEN öffentlichen Künstler-Seiten einheitlich aus der DB."""

    def __init__(self, asgi_app, SessionLocal):
        self.asgi_app = asgi_app
        self.SessionLocal = SessionLocal

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method", "GET") != "GET":
            await self.asgi_app(scope, receive, send)
            return

        start_message = None
        chunks = []

        async def capture_send(message):
            nonlocal start_message
            if message["type"] == "http.response.start":
                start_message = message
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if not message.get("more_body", False):
                    raw = b"".join(chunks)
                    status = start_message.get("status", 200) if start_message else 200
                    headers = list(start_message.get("headers", [])) if start_message else []
                    ctype = ""
                    for k, v in headers:
                        if k.lower() == b"content-type":
                            ctype = v.decode("latin1", errors="ignore").lower()
                            break
                    if status == 200 and "text/html" in ctype:
                        try:
                            req_path = scope.get("path", "")
                            m_menu = re.match(r"^/agency/artists/(\d+)/website/menue/?$", req_path)
                            m_slug = re.match(r"^/@([^/]+)(/.*)?$", req_path)
                            if m_menu or m_slug:
                                body_txt = raw.decode("utf-8")
                                if m_menu:
                                    body_txt = _patch_menu_editor_html(body_txt, int(m_menu.group(1)))
                                elif m_slug and '<nav aria-label="Website"' in body_txt:
                                    slug = urllib.parse.unquote(m_slug.group(1))
                                    rel_path = m_slug.group(2) or "/"
                                    db = self.SessionLocal()
                                    try:
                                        art = _get_artist_by_slug(db, slug)
                                        if art:
                                            root = "" if scope.get("sal_custom_domain") else f"/@{art['slug']}"
                                            body_txt = _replace_public_nav_from_db(body_txt, db, art, root, rel_path)
                                    finally:
                                        db.close()
                                raw = body_txt.encode("utf-8")
                                headers = [(k, v) for k, v in headers if k.lower() != b"content-length"]
                                headers.append((b"content-length", str(len(raw)).encode("ascii")))
                                start_message = {**start_message, "headers": headers}
                        except Exception:
                            pass
                    if start_message is not None:
                        await send(start_message)
                    await send({"type": "http.response.body", "body": raw, "more_body": False})
            else:
                await send(message)

        await self.asgi_app(scope, receive, capture_send)


def register_plugin(app, SessionLocal, get_current_user):
    db_init = SessionLocal()
    try:
        ensure_custom_menu_tables(db_init)
    finally:
        db_init.close()

    if not getattr(app, "_sal_cm_v3_mw_installed", False):
        app.add_middleware(_UnifiedArtistMenuMiddleware, SessionLocal=SessionLocal)
        app._sal_cm_v3_mw_installed = True

    @router.get("/api/artist-custom-menu/ui.js")
    def api_cm_ui_js():
        return HTMLResponse(
            content=CUSTOM_MENU_UI_JS,
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    @router.get("/api/artist-custom-menu/{artist_id}/items")
    def api_cm_list(artist_id: int, request: Request):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            return JSONResponse(
                {
                    "ok": True,
                    "items": _list_custom_items(db, artist_id),
                    "plugin_modules": _get_active_plugin_modules(db, artist_id),
                    "full_order": _get_full_order(db, artist_id),
                },
                headers={"Cache-Control": "no-store"},
            )
        finally:
            db.close()

    @router.post("/api/artist-custom-menu/{artist_id}/items")
    def api_cm_add(artist_id: int, label: str = Form(...), target_url: str = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            clean_label = label.strip()[:80]
            if not clean_label:
                raise HTTPException(400, "Bitte einen Namen für den Menüpunkt eingeben.")
            norm_url, is_ext = _normalize_target_url(target_url)
            ensure_custom_menu_tables(db)
            max_row = db.execute(
                text("SELECT COALESCE(MAX(sort_order), 0) FROM agency_artist_custom_menu_items WHERE artist_id = :aid"),
                {"aid": int(artist_id)},
            ).fetchone()
            next_order = int(max_row[0] if max_row else 0) + 1
            db.execute(
                text(
                    "INSERT INTO agency_artist_custom_menu_items (artist_id, label, target_url, is_external, sort_order) "
                    "VALUES (:aid, :lbl, :url, :ext, :ord)"
                ),
                {"aid": int(artist_id), "lbl": clean_label, "url": norm_url, "ext": is_ext, "ord": next_order},
            )
            db.commit()
            return JSONResponse(
                {
                    "ok": True,
                    "items": _list_custom_items(db, artist_id),
                    "plugin_modules": _get_active_plugin_modules(db, artist_id),
                    "full_order": _get_full_order(db, artist_id),
                }
            )
        finally:
            db.close()

    @router.post("/api/artist-custom-menu/{artist_id}/order")
    def api_cm_save_order(artist_id: int, full_order: str = Form(""), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            keys = [k.strip() for k in full_order.split(",") if k.strip()]
            _save_full_order(db, artist_id, keys)
            return JSONResponse({"ok": True})
        finally:
            db.close()

    @router.post("/api/artist-custom-menu/{artist_id}/delete")
    def api_cm_delete(artist_id: int, item_id: int = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not _user_can_manage_artist(db, user, artist_id):
                raise HTTPException(403, "Keine Berechtigung.")
            db.execute(
                text("DELETE FROM agency_artist_custom_menu_items WHERE id = :id AND artist_id = :aid"),
                {"id": int(item_id), "aid": int(artist_id)},
            )
            cur_order = [k for k in _get_full_order(db, artist_id) if k != f"custom_{int(item_id)}"]
            _save_full_order(db, artist_id, cur_order)
            db.commit()
            return JSONResponse(
                {
                    "ok": True,
                    "items": _list_custom_items(db, artist_id),
                    "plugin_modules": _get_active_plugin_modules(db, artist_id),
                    "full_order": cur_order,
                }
            )
        finally:
            db.close()

    app.include_router(router)
