# ==============================================================================
# SAL Wiki – MediaWiki-inspiriertes Wissensportal (wiki.sal-sys.de / /SALWiki)
# ------------------------------------------------------------------------------
# Single Source of Truth:
#   - Liest & bearbeitet Git-Wiki-Artikel direkt aus der SAL-Git-Datenbank
#     (`salgit.git_wiki_pages`), sodass nur ein Datenbestand gepflegt wird.
#   - Speichert zusätzliche eigenständige Wiki-Einträge & Versionshistorie in
#     der eigenen Datenbank `sal_wiki` auf demselben PostgreSQL-Server.
#   - Nutzt bounded Connection-Pools + optionales Redis-Caching zur Entlastung.
# ==============================================================================

from __future__ import annotations

from datetime import datetime, timezone
from html import escape as e
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
import jwt
from sqlalchemy import Column, Integer, String, Text, create_engine, text
from sqlalchemy.orm import declarative_base, sessionmaker

try:
    import redis as _redis_mod
except Exception:
    _redis_mod = None


def _read_version() -> str:
    for p in ("/app/VERSION", "/workspace/VERSION"):
        try:
            fp = Path(p)
            if fp.is_file():
                v = fp.read_text(encoding="utf-8").strip()
                if v:
                    return v[:32]
        except Exception:
            pass
    return "2.0.12"


APP_VERSION = _read_version()
_BASE_GIT_DB = os.getenv("SAL_GIT_DATABASE_URL") or os.getenv("DATABASE_URL", "postgresql+psycopg2://agency:agency@database:5432/salgit")
WIKI_DB_URL = os.getenv("SAL_WIKI_DATABASE_URL") or re.sub(r"/[^/?]+(\?.*)?$", r"/sal_wiki\1", _BASE_GIT_DB)
GIT_DB_URL = _BASE_GIT_DB
REDIS_URL = (os.getenv("REDIS_URL") or "").strip()
SSO_SECRET = (os.getenv("SAL_SUITE_SSO_SECRET") or os.getenv("SAL_SESSION_SECRET") or "sal-wiki-secret").strip()
SSO_PUBLIC_URL = (os.getenv("SAL_SSO_URL") or "/sso").rstrip("/")
GIT_PUBLIC_URL = (os.getenv("SAL_GIT_PUBLIC_URL") or "https://git.sal-sys.de").rstrip("/")
PUBLIC_URL = (os.getenv("SAL_PUBLIC_URL") or "https://sal-sys.de").rstrip("/")

# Bounded pools to keep PostgreSQL connection count strictly controlled
wiki_engine = create_engine(WIKI_DB_URL, pool_size=2, max_overflow=3, pool_recycle=300, pool_pre_ping=True, future=True)
git_engine = create_engine(GIT_DB_URL, pool_size=2, max_overflow=2, pool_recycle=300, pool_pre_ping=True, future=True)
WikiSession = sessionmaker(bind=wiki_engine, autocommit=False, autoflush=False)
Base = declarative_base()

_redis_client = None
if REDIS_URL and _redis_mod is not None:
    try:
        _redis_client = _redis_mod.Redis.from_url(REDIS_URL, socket_connect_timeout=1, socket_timeout=1, decode_responses=True)
    except Exception:
        _redis_client = None


class WikiPage(Base):
    __tablename__ = "wiki_standalone_pages"
    id = Column(Integer, primary_key=True, autoincrement=True)
    slug = Column(String(160), unique=True, nullable=False, index=True)
    title = Column(String(240), nullable=False)
    category = Column(String(100), nullable=False, default="Allgemein")
    content = Column(Text, nullable=False, default="")
    author = Column(String(80), nullable=False, default="admin")
    updated_at = Column(String(64), nullable=False, default="")


class WikiRevision(Base):
    __tablename__ = "wiki_revisions"
    id = Column(Integer, primary_key=True, autoincrement=True)
    page_ref = Column(String(220), nullable=False, index=True)
    title = Column(String(240), nullable=False)
    summary = Column(String(240), nullable=False, default="")
    content = Column(Text, nullable=False, default="")
    author = Column(String(80), nullable=False, default="admin")
    created_at = Column(String(64), nullable=False, default="")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slugify(value: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9äöüÄÖÜß._-]+", "-", (value or "").strip()).strip("-")
    return s[:140] or "seite"


def _cache_get(key: str) -> str | None:
    if _redis_client is None:
        return None
    try:
        return _redis_client.get(key)
    except Exception:
        return None


def _cache_set(key: str, val: str, ttl: int = 120) -> None:
    if _redis_client is None:
        return
    try:
        _redis_client.setex(key, ttl, val)
    except Exception:
        pass


def _cache_invalidate(prefix: str = "salwiki:") -> None:
    if _redis_client is None:
        return
    try:
        for k in _redis_client.scan_iter(f"{prefix}*"):
            _redis_client.delete(k)
    except Exception:
        pass


def _ensure_wiki_db() -> None:
    if not WIKI_DB_URL.startswith("postgresql"):
        return
    try:
        from sqlalchemy.engine import make_url
        url_obj = make_url(WIKI_DB_URL)
        target_db = (url_obj.database or "").strip()
        if target_db and re.fullmatch(r"[A-Za-z0-9_]+", target_db):
            for adm in ("postgres", "agency"):
                try:
                    tmp = create_engine(url_obj.set(database=adm), isolation_level="AUTOCOMMIT")
                    with tmp.connect() as c:
                        if not c.execute(text("SELECT 1 FROM pg_database WHERE datname=:d"), {"d": target_db}).scalar():
                            c.execute(text(f'CREATE DATABASE "{target_db}"'))
                    tmp.dispose()
                    break
                except Exception:
                    continue
    except Exception:
        pass


def init_db() -> None:
    _ensure_wiki_db()
    Base.metadata.create_all(bind=wiki_engine)
    with WikiSession() as db:
        if not db.query(WikiPage).filter(WikiPage.slug == "Hauptseite").first():
            db.add(WikiPage(
                slug="Hauptseite",
                title="Willkommen im SAL Suite Wiki",
                category="Start",
                content=(
                    "== Willkommen ==\n\n"
                    "Dies ist das zentrale Wissensportal der **SAL Suite**.\n\n"
                    "=== Verknüpfung mit SAL Git ===\n"
                    "Alle Wiki-Seiten aus öffentlichen Repositories auf SAL Git werden hier direkt und ohne doppelte Datenhaltung angezeigt und können an einer Stelle gepflegt werden.\n\n"
                    "=== Eigene Artikel ===\n"
                    "Über **Neuer Artikel** in der linken Seitenleiste kannst du jederzeit zusätzliche Dokumentationen, Anleitungen und Handbücher anlegen.\n"
                ),
                author="system",
                updated_at=_now_iso(),
            ))
            db.commit()


app = FastAPI(title="SAL Wiki", version=APP_VERSION)


@app.on_event("startup")
def on_startup():
    try:
        init_db()
    except Exception:
        pass


def _base(request: Request) -> str:
    p = (request.headers.get("x-forwarded-prefix") or "").strip().rstrip("/")
    return p if p.startswith("/") else ""


def _current_editor(request: Request) -> str | None:
    tok = request.cookies.get("sal_wiki_session") or request.cookies.get("sal_session") or ""
    if not tok:
        return None
    try:
        data = jwt.decode(tok, SSO_SECRET, algorithms=["HS256"], options={"verify_aud": False})
        return str(data.get("sub") or data.get("username") or "").strip() or None
    except Exception:
        return None


def _render_wiki_markup(raw: str, base_prefix: str = "") -> tuple[str, list[tuple[int, str, str]]]:
    """Renders MediaWiki headings (== H2 ==), Markdown headings, bold/italic, code blocks, lists & [[WikiLinks]]."""
    lines = (raw or "").splitlines()
    out: list[str] = []
    toc: list[tuple[int, str, str]] = []
    in_code = False
    in_ul = False

    def _inline(text_in: str) -> str:
        s = e(text_in)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", s)
        s = re.sub(
            r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]",
            lambda m: f'<a href="{e(base_prefix)}/wiki/{quote(_slugify(m.group(1)))}">{m.group(2) or m.group(1)}</a>',
            s,
        )
        s = re.sub(
            r"\[([^\]]+)\]\((https?://[^)]+)\)",
            r'<a href="\2" target="_blank" rel="noopener">\1 ↗</a>',
            s,
        )
        return s

    for line in lines:
        if line.strip().startswith("```"):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            out.append("<pre><code>" if not in_code else "</code></pre>")
            in_code = not in_code
            continue
        if in_code:
            out.append(e(line))
            continue

        # MediaWiki == Heading == or Markdown ## Heading
        m_mw = re.match(r"^(={2,4})\s*(.+?)\s*\1\s*$", line.strip())
        m_md = re.match(r"^(#{1,4})\s+(.+)$", line.strip())
        if m_mw or m_md:
            if in_ul:
                out.append("</ul>")
                in_ul = False
            lvl = len(m_mw.group(1)) if m_mw else min(4, max(2, len(m_md.group(1)) + 1))
            htxt = (m_mw.group(2) if m_mw else m_md.group(2)).strip()
            hid = _slugify(htxt).lower()
            toc.append((lvl, htxt, hid))
            out.append(f'<h{lvl} id="{e(hid)}">{_inline(htxt)}</h{lvl}>')
            continue

        m_li = re.match(r"^[-*]\s+(.+)$", line.strip())
        if m_li:
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{_inline(m_li.group(1))}</li>")
            continue
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if not line.strip():
            out.append("")
        else:
            out.append(f"<p>{_inline(line)}</p>")

    if in_ul:
        out.append("</ul>")
    if in_code:
        out.append("</code></pre>")
    return "\n".join(out), toc


def _fetch_git_wiki_pages(q: str = "") -> list[dict[str, Any]]:
    """Reads Wiki pages directly from SAL GitHub's `salgit` database (Single Source of Truth)."""
    cache_key = f"salwiki:gitpages:{q.lower().strip()}"
    cached = _cache_get(cache_key)
    if cached:
        try:
            return json.loads(cached)
        except Exception:
            pass
    rows: list[dict[str, Any]] = []
    try:
        with git_engine.connect() as conn:
            sql = text("""
                SELECT w.id, w.repo_id, w.slug, w.title, w.content, w.author_username, w.updated_at,
                       r.slug AS repo_slug, r.name AS repo_name, u.username AS owner_username
                FROM git_wiki_pages w
                JOIN git_repos r ON r.id = w.repo_id
                JOIN git_users u ON u.id = r.owner_id
                WHERE r.is_private = FALSE
                ORDER BY r.name ASC, w.title ASC
                LIMIT 250
            """)
            for r in conn.execute(sql).mappings():
                item = {
                    "id": int(r["id"]),
                    "repo_id": int(r["repo_id"]),
                    "owner": str(r["owner_username"]),
                    "repo_slug": str(r["repo_slug"]),
                    "repo_name": str(r["repo_name"]),
                    "slug": str(r["slug"]),
                    "title": str(r["title"]),
                    "content": str(r["content"] or ""),
                    "author": str(r["author_username"] or ""),
                    "updated_at": str(r["updated_at"] or ""),
                }
                if not q or q.lower() in (item["title"] + " " + item["content"] + " " + item["repo_name"]).lower():
                    rows.append(item)
        _cache_set(cache_key, json.dumps(rows), ttl=60)
    except Exception:
        pass
    return rows


def _render_mediawiki_layout(
    request: Request,
    *,
    title: str,
    body_html: str,
    toc: list[tuple[int, str, str]] | None = None,
    active_tab: str = "read",
    edit_href: str = "",
    read_href: str = "",
    git_source_url: str = "",
    search_q: str = "",
) -> HTMLResponse:
    b = _base(request)
    git_pages = _fetch_git_wiki_pages()
    with WikiSession() as db:
        standalone = db.query(WikiPage).order_by(WikiPage.category, WikiPage.title).all()

    git_nav = "".join(
        f'<li><a href="{b}/git/{quote(p["owner"])}/{quote(p["repo_slug"])}/{quote(p["slug"])}">{e(p["repo_name"])}: {e(p["title"])}</a></li>'
        for p in git_pages[:30]
    ) or '<li style="color:#64748b">Noch keine Git-Wiki-Seiten</li>'
    local_nav = "".join(
        f'<li><a href="{b}/wiki/{quote(p.slug)}">{e(p.title)}</a></li>'
        for p in standalone[:30]
    )
    toc_html = ""
    if toc:
        toc_items = "".join(f'<li style="margin-left:{(lvl-2)*14}px"><a href="#{e(hid)}">{e(htxt)}</a></li>' for lvl, htxt, hid in toc)
        toc_html = f'<div class="mw-toc"><strong>Inhaltsverzeichnis</strong><ol>{toc_items}</ol></div>'

    tabs = []
    if read_href:
        tabs.append(f'<a class="mw-tab {"active" if active_tab=="read" else ""}" href="{e(read_href)}">Artikel</a>')
    if edit_href:
        tabs.append(f'<a class="mw-tab {"active" if active_tab=="edit" else ""}" href="{e(edit_href)}">Bearbeiten</a>')
    if git_source_url:
        tabs.append(f'<a class="mw-tab" href="{e(git_source_url)}" target="_blank" rel="noopener">In SAL Git öffnen ↗</a>')

    html_doc = f"""<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
  <title>{e(title)} – SAL Wiki</title>
  <style>
    :root {{ --bg:#f8f9fa; --surface:#ffffff; --border:#a2a9b1; --border-soft:#eaecf0; --text:#202122; --link:#3366cc; --muted:#54595d; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Liberation Sans',sans-serif; background:var(--bg); color:var(--text); line-height:1.6; }}
    a {{ color:var(--link); text-decoration:none; }}
    a:hover {{ text-decoration:underline; }}
    .mw-shell {{ display:grid; grid-template-columns:230px minmax(0,1fr); min-height:100vh; }}
    .mw-sidebar {{ background:#f6f6f6; border-right:1px solid var(--border-soft); padding:18px 16px; font-size:13px; }}
    .mw-logo {{ font-family:Georgia,'Times New Roman',serif; font-size:20px; font-weight:700; color:#111; margin-bottom:16px; display:block; }}
    .mw-logo small {{ display:block; font-family:system-ui,sans-serif; font-size:11px; color:var(--muted); font-weight:400; }}
    .mw-nav-h {{ font-size:11px; text-transform:uppercase; letter-spacing:.05em; color:var(--muted); border-bottom:1px solid var(--border-soft); padding-bottom:4px; margin:16px 0 6px; font-weight:700; }}
    .mw-sidebar ul {{ list-style:none; margin:0; padding:0; display:grid; gap:4px; }}
    .mw-main-wrap {{ display:flex; flex-direction:column; min-width:0; }}
    .mw-topbar {{ background:#fff; border-bottom:1px solid var(--border-soft); padding:10px 24px; display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; }}
    .mw-search {{ display:flex; gap:6px; flex:1; max-width:440px; }}
    .mw-search input {{ flex:1; padding:7px 10px; border:1px solid var(--border); border-radius:3px; font:inherit; }}
    .mw-search button,.mw-btn {{ padding:7px 12px; border:1px solid var(--border); background:#f8f9fa; color:var(--text); border-radius:3px; cursor:pointer; font:inherit; font-weight:600; }}
    .mw-btn-primary {{ background:#3366cc; border-color:#3366cc; color:#fff; }}
    .mw-tabs {{ display:flex; gap:6px; padding:12px 28px 0; background:linear-gradient(#f8f9fa,#fff); border-bottom:1px solid var(--border); }}
    .mw-tab {{ padding:7px 14px; border:1px solid transparent; border-bottom:0; font-size:13px; color:var(--link); }}
    .mw-tab.active {{ background:#fff; border-color:var(--border); color:#000; font-weight:700; margin-bottom:-1px; }}
    .mw-content {{ background:#fff; padding:24px 32px 48px; flex:1; max-width:980px; }}
    .mw-content h1 {{ font-family:Georgia,'Times New Roman',serif; font-weight:400; font-size:28px; border-bottom:1px solid var(--border); padding-bottom:6px; margin-top:0; }}
    .mw-content h2 {{ font-family:Georgia,'Times New Roman',serif; font-weight:400; font-size:21px; border-bottom:1px solid var(--border-soft); padding-bottom:4px; margin-top:24px; }}
    .mw-toc {{ display:inline-block; background:#f8f9fa; border:1px solid var(--border); padding:12px 18px; margin:12px 0 20px; font-size:13px; }}
    .mw-toc ol {{ margin:6px 0 0; padding-left:18px; }}
    pre {{ background:#f8f9fa; border:1px solid var(--border-soft); padding:12px; overflow:auto; border-radius:3px; }}
    code {{ background:#f1f5f9; padding:1px 5px; border-radius:3px; font-size:0.92em; }}
    textarea,input[type=text] {{ width:100%; padding:9px 10px; border:1px solid var(--border); border-radius:3px; font:inherit; }}
    @media(max-width:860px){{ .mw-shell {{ grid-template-columns:1fr; }} .mw-sidebar {{ border-right:0; border-bottom:1px solid var(--border-soft); }} }}
  </style>
</head>
<body>
<div class="mw-shell">
  <aside class="mw-sidebar">
    <a class="mw-logo" href="{b}/">📚 SAL Wiki<small>v{e(APP_VERSION)} · Git-verknüpft</small></a>
    <div class="mw-nav-h">Navigation</div>
    <ul>
      <li><a href="{b}/wiki/Hauptseite">🏠 Hauptseite</a></li>
      <li><a href="{b}/new">➕ Neuer Artikel</a></li>
      <li><a href="{b}/search">🔍 Alle Artikel</a></li>
      <li><a href="{e(GIT_PUBLIC_URL)}" target="_blank" rel="noopener">💻 SAL Git ↗</a></li>
      <li><a href="{e(PUBLIC_URL)}">🌐 SAL Suite</a></li>
    </ul>
    <div class="mw-nav-h">Wiki-Artikel</div>
    <ul>{local_nav}</ul>
    <div class="mw-nav-h">SAL Git Projekt-Wikis</div>
    <ul>{git_nav}</ul>
  </aside>
  <div class="mw-main-wrap">
    <header class="mw-topbar">
      <form class="mw-search" method="get" action="{b}/search">
        <input type="search" name="q" value="{e(search_q)}" placeholder="SAL Wiki &amp; Git-Wikis durchsuchen …">
        <button type="submit">Suchen</button>
      </form>
      <div style="font-size:13px;display:flex;gap:10px;align-items:center">
        <a class="mw-btn mw-btn-primary" href="{b}/new">+ Artikel erstellen</a>
        <a href="{e(SSO_PUBLIC_URL)}">SSO</a>
      </div>
    </header>
    <div class="mw-tabs">{"".join(tabs)}</div>
    <main class="mw-content">
      <h1>{e(title)}</h1>
      {toc_html}
      {body_html}
    </main>
  </div>
</div>
</body></html>"""
    return HTMLResponse(html_doc)


@app.get("/health")
def health():
    return {"status": "ok", "service": "sal-wiki", "version": APP_VERSION, "redis": _redis_client is not None}


@app.get("/", response_class=HTMLResponse)
def wiki_home(request: Request):
    return RedirectResponse(_base(request) + "/wiki/Hauptseite", status_code=302)


@app.get("/search", response_class=HTMLResponse)
def wiki_search(request: Request, q: str = ""):
    b = _base(request)
    ql = q.strip().lower()
    git_hits = _fetch_git_wiki_pages(q=q)
    with WikiSession() as db:
        local_all = db.query(WikiPage).order_by(WikiPage.title.asc()).all()
    local_hits = [p for p in local_all if not ql or ql in (p.title + " " + p.content + " " + p.category).lower()]
    items_html = "<h2>Wiki-Artikel</h2><ul>" + (
        "".join(f'<li><a href="{b}/wiki/{quote(p.slug)}"><strong>{e(p.title)}</strong></a> <small>({e(p.category)})</small></li>' for p in local_hits)
        or "<li>Keine Treffer.</li>"
    ) + "</ul><h2>Verknüpfte SAL-Git-Wikis</h2><ul>" + (
        "".join(f'<li><a href="{b}/git/{quote(p["owner"])}/{quote(p["repo_slug"])}/{quote(p["slug"])}"><strong>{e(p["repo_name"])} / {e(p["title"])}</strong></a></li>' for p in git_hits)
        or "<li>Keine Treffer.</li>"
    ) + "</ul>"
    return _render_mediawiki_layout(request, title=f"Suche: {q}" if q else "Alle Artikel", body_html=items_html, search_q=q)


@app.get("/new", response_class=HTMLResponse)
def wiki_new_form(request: Request):
    b = _base(request)
    form_html = f"""
    <form method="post" action="{b}/wiki/save" style="display:grid;gap:12px">
      <label><strong>Titel</strong><input type="text" name="title" required maxlength="240" placeholder="z. B. Installation auf Debian"></label>
      <label><strong>Kategorie</strong><input type="text" name="category" value="Anleitung" maxlength="100"></label>
      <label><strong>Inhalt (MediaWiki == Überschrift == oder Markdown)</strong><textarea name="content" rows="16" required placeholder="== Einführung ==&#10;Text ..."></textarea></label>
      <label><strong>Bearbeitungs-Zusammenfassung</strong><input type="text" name="summary" maxlength="240" placeholder="Artikel erstellt"></label>
      <div><button class="mw-btn mw-btn-primary" type="submit">💾 Artikel veröffentlichen</button></div>
    </form>"""
    return _render_mediawiki_layout(request, title="Neuen Wiki-Artikel erstellen", body_html=form_html, active_tab="edit")


@app.get("/wiki/{slug}", response_class=HTMLResponse)
def wiki_view_page(request: Request, slug: str):
    b = _base(request)
    with WikiSession() as db:
        page = db.query(WikiPage).filter(WikiPage.slug == slug).first()
    if not page:
        return _render_mediawiki_layout(
            request,
            title=slug,
            body_html=f'<p>Dieser Artikel existiert noch nicht. <a href="{b}/new">Jetzt erstellen →</a></p>',
        )
    rendered, toc = _render_wiki_markup(page.content, base_prefix=b)
    meta = f'<p style="font-size:12px;color:#54595d;border-top:1px solid #eaecf0;padding-top:10px;margin-top:28px">Kategorie: <strong>{e(page.category)}</strong> · Zuletzt bearbeitet: {e(page.updated_at[:19])} von {e(page.author)}</p>'
    return _render_mediawiki_layout(
        request,
        title=page.title,
        body_html=rendered + meta,
        toc=toc,
        active_tab="read",
        read_href=f"{b}/wiki/{quote(page.slug)}",
        edit_href=f"{b}/wiki/{quote(page.slug)}/edit",
    )


@app.get("/wiki/{slug}/edit", response_class=HTMLResponse)
def wiki_edit_page(request: Request, slug: str):
    b = _base(request)
    with WikiSession() as db:
        page = db.query(WikiPage).filter(WikiPage.slug == slug).first()
    if not page:
        raise HTTPException(404)
    form_html = f"""
    <form method="post" action="{b}/wiki/save" style="display:grid;gap:12px">
      <input type="hidden" name="slug" value="{e(page.slug)}">
      <label><strong>Titel</strong><input type="text" name="title" value="{e(page.title)}" required maxlength="240"></label>
      <label><strong>Kategorie</strong><input type="text" name="category" value="{e(page.category)}" maxlength="100"></label>
      <label><strong>Inhalt</strong><textarea name="content" rows="18" required>{e(page.content)}</textarea></label>
      <label><strong>Zusammenfassung</strong><input type="text" name="summary" maxlength="240" placeholder="Was wurde geändert?"></label>
      <div><button class="mw-btn mw-btn-primary" type="submit">💾 Änderungen speichern</button></div>
    </form>"""
    return _render_mediawiki_layout(
        request,
        title=f"Bearbeiten: {page.title}",
        body_html=form_html,
        active_tab="edit",
        read_href=f"{b}/wiki/{quote(page.slug)}",
        edit_href=f"{b}/wiki/{quote(page.slug)}/edit",
    )


@app.post("/wiki/save")
def wiki_save_page(
    request: Request,
    title: str = Form(...),
    content: str = Form(...),
    category: str = Form("Allgemein"),
    slug: str = Form(""),
    summary: str = Form(""),
):
    b = _base(request)
    author = _current_editor(request) or "admin"
    final_slug = _slugify(slug or title)
    now = _now_iso()
    with WikiSession() as db:
        page = db.query(WikiPage).filter(WikiPage.slug == final_slug).first()
        if page:
            page.title = title.strip()[:240]
            page.category = category.strip()[:100] or "Allgemein"
            page.content = content
            page.author = author
            page.updated_at = now
        else:
            page = WikiPage(
                slug=final_slug,
                title=title.strip()[:240],
                category=category.strip()[:100] or "Allgemein",
                content=content,
                author=author,
                updated_at=now,
            )
            db.add(page)
        db.add(WikiRevision(page_ref=f"wiki:{final_slug}", title=page.title, summary=summary[:240], content=content, author=author, created_at=now))
        db.commit()
    _cache_invalidate()
    return RedirectResponse(f"{b}/wiki/{quote(final_slug)}", status_code=303)


@app.get("/git/{owner}/{repo_slug}/{page_slug}", response_class=HTMLResponse)
def git_wiki_view(request: Request, owner: str, repo_slug: str, page_slug: str):
    """Displays a SAL GitHub wiki page directly in MediaWiki style (Single Source of Truth)."""
    b = _base(request)
    row = None
    try:
        with git_engine.connect() as conn:
            row = conn.execute(
                text("""
                    SELECT w.id, w.slug, w.title, w.content, w.author_username, w.updated_at,
                           r.name AS repo_name, r.slug AS repo_slug, u.username AS owner_username
                    FROM git_wiki_pages w
                    JOIN git_repos r ON r.id = w.repo_id
                    JOIN git_users u ON u.id = r.owner_id
                    WHERE u.username = :o AND r.slug = :r AND w.slug = :s AND r.is_private = FALSE
                """),
                {"o": owner, "r": repo_slug, "s": page_slug},
            ).mappings().first()
    except Exception:
        row = None
    if not row:
        raise HTTPException(404, "Git-Wiki-Seite nicht gefunden.")
    rendered, toc = _render_wiki_markup(str(row["content"] or ""), base_prefix=b)
    git_link = f"{GIT_PUBLIC_URL}/{quote(owner)}/{quote(repo_slug)}/wiki/{quote(page_slug)}"
    meta = f'<p style="font-size:12px;color:#54595d;border-top:1px solid #eaecf0;padding-top:10px;margin-top:28px">Synchronisiert mit SAL Git: <strong>{e(row["owner_username"])}/{e(row["repo_name"])}</strong> · Zuletzt bearbeitet: {e(str(row["updated_at"])[:19])}</p>'
    return _render_mediawiki_layout(
        request,
        title=f'{row["title"]} ({row["repo_name"]})',
        body_html=rendered + meta,
        toc=toc,
        active_tab="read",
        read_href=f"{b}/git/{quote(owner)}/{quote(repo_slug)}/{quote(page_slug)}",
        edit_href=f"{b}/git/{quote(owner)}/{quote(repo_slug)}/{quote(page_slug)}/edit",
        git_source_url=git_link,
    )


@app.get("/git/{owner}/{repo_slug}/{page_slug}/edit", response_class=HTMLResponse)
def git_wiki_edit(request: Request, owner: str, repo_slug: str, page_slug: str):
    b = _base(request)
    with git_engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT w.id, w.slug, w.title, w.content
                FROM git_wiki_pages w
                JOIN git_repos r ON r.id = w.repo_id
                JOIN git_users u ON u.id = r.owner_id
                WHERE u.username = :o AND r.slug = :r AND w.slug = :s AND r.is_private = FALSE
            """),
            {"o": owner, "r": repo_slug, "s": page_slug},
        ).mappings().first()
    if not row:
        raise HTTPException(404)
    form_html = f"""
    <p style="font-size:13px;color:#1e40af;background:#eff6ff;border:1px solid #bfdbfe;padding:10px 12px;border-radius:4px">
      Änderungen werden direkt im verknüpften <strong>SAL Git Wiki</strong> gespeichert (ein einziger Datenbestand).
    </p>
    <form method="post" action="{b}/git/{quote(owner)}/{quote(repo_slug)}/{quote(page_slug)}/save" style="display:grid;gap:12px">
      <label><strong>Titel</strong><input type="text" name="title" value="{e(row['title'])}" required maxlength="240"></label>
      <label><strong>Inhalt</strong><textarea name="content" rows="18" required>{e(row['content'] or '')}</textarea></label>
      <div><button class="mw-btn mw-btn-primary" type="submit">💾 Direkt im Git-Wiki speichern</button></div>
    </form>"""
    return _render_mediawiki_layout(
        request,
        title=f"Git-Wiki bearbeiten: {row['title']}",
        body_html=form_html,
        active_tab="edit",
        read_href=f"{b}/git/{quote(owner)}/{quote(repo_slug)}/{quote(page_slug)}",
    )


@app.post("/git/{owner}/{repo_slug}/{page_slug}/save")
def git_wiki_save(request: Request, owner: str, repo_slug: str, page_slug: str, title: str = Form(...), content: str = Form(...)):
    b = _base(request)
    author = _current_editor(request) or "admin"
    with git_engine.begin() as conn:
        conn.execute(
            text("""
                UPDATE git_wiki_pages w
                SET title = :t, content = :c, author_username = :a, updated_at = NOW()
                FROM git_repos r
                JOIN git_users u ON u.id = r.owner_id
                WHERE w.repo_id = r.id AND u.username = :o AND r.slug = :r AND w.slug = :s
            """),
            {"t": title.strip()[:240], "c": content, "a": author, "o": owner, "r": repo_slug, "s": page_slug},
        )
    _cache_invalidate()
    return RedirectResponse(f"{b}/git/{quote(owner)}/{quote(repo_slug)}/{quote(page_slug)}", status_code=303)
