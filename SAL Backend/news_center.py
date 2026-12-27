"""SAL Backend – Zentrale News-Verwaltung (Lokale News & Empfang globaler News)."""
from __future__ import annotations

import html
from urllib.parse import quote

import httpx
from fastapi import Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse


def install_news_center(app, require_admin, render_page, base_fn, agency_internal_url: str, can_send_global: bool = False):
    @app.get("/news-center", response_class=HTMLResponse)
    def news_center_page(request: Request, flash: str = "", error: str = ""):
        actor = require_admin(request)
        if not isinstance(actor, str):
            return actor
        b = base_fn(request)
        data = {"platforms": [], "local_items": [], "received_global": []}
        try:
            with httpx.Client(timeout=4.0, trust_env=False) as client:
                r = client.get(f"{agency_internal_url}/internal/news/all")
                if r.status_code == 200:
                    data = r.json()
        except Exception as exc:
            error = error or f"News-Hub nicht erreichbar: {exc}"

        platforms = data.get("platforms") or [
            ["videos", "🎬 SAL Videos"], ["music", "🎵 SAL Music"], ["chat", "💬 SAL Chat"],
            ["social", "🌐 SAL Social"], ["cloud", "☁️ SAL Cloud"], ["photos", "🖼️ SAL Photos"],
            ["artist", "🎤 SAL Artist & News-Seiten"], ["backend", "⚙️ SAL Backend"],
        ]
        target_checks = "".join(
            f'<label style="display:inline-flex;align-items:center;gap:6px;margin-right:12px;margin-bottom:6px;font-weight:600">'
            f'<input type="checkbox" name="targets" value="{html.escape(str(k))}" checked style="width:auto">{html.escape(str(lbl))}</label>'
            for k, lbl in platforms
        )

        local_rows = ""
        for it in data.get("local_items") or []:
            t_badges = " ".join(f'<span class="badge badge-info">{html.escape(str(t))}</span>' for t in (it.get("targets") or []))
            st_b = '<span class="badge badge-ok">Aktiv</span>' if it.get("is_active") else '<span class="badge">Pausiert</span>'
            local_rows += f"""<tr>
              <td><strong>{html.escape(str(it.get('title') or ''))}</strong><br><small style="color:#475569">{html.escape(str(it.get('body') or '')[:140])}</small></td>
              <td>{t_badges or '<span class="badge">Alle</span>'}</td>
              <td>{st_b}<br><small>{html.escape(str(it.get('created_at') or '')[:16])}</small></td>
              <td style="display:flex;gap:6px;flex-wrap:wrap">
                <form method="post" action="{b}/news-center/toggle" style="margin:0"><input type="hidden" name="item_id" value="{int(it['id'])}"><button class="btn btn-sm" type="submit">{'Pausieren' if it.get('is_active') else 'Aktivieren'}</button></form>
                <form method="post" action="{b}/news-center/delete" style="margin:0"><input type="hidden" name="item_id" value="{int(it['id'])}"><button class="btn btn-sm btn-danger" type="submit">Löschen</button></form>
              </td></tr>"""

        recv_rows = ""
        for g in data.get("received_global") or []:
            recv_rows += f"""<tr>
              <td><strong>{html.escape(str(g.get('title') or ''))}</strong><br><small style="color:#475569">{html.escape(str(g.get('body') or '')[:160])}</small></td>
              <td>{html.escape(', '.join(g.get('targets') or ['Alle']))}</td>
              <td><small>{html.escape(str(g.get('created_at') or '')[:16])}</small></td>
            </tr>"""

        body = f"""
        <div class="card">
          <h2 style="margin-top:0;">📰 Neue Plattform-News veröffentlichen</h2>
          <p style="color:#475569;margin-top:0;">Steuere gezielt, auf welchen Plattformen (Video, Music, Chat, Social, Cloud, Photos, Artist-News-Seiten, Backend) deine News im News-Symbol oben rechts erscheinen.</p>
          <form method="post" action="{b}/news-center/create" style="display:flex;flex-direction:column;gap:12px;">
            <div><label>Überschrift</label><input type="text" name="title" required maxlength="200" placeholder="z. B. Wartungshinweis oder neues Feature"></div>
            <div><label>Nachricht / Inhalt</label><textarea name="body" rows="4" required maxlength="4000" placeholder="Details zur Neuigkeit..."></textarea></div>
            <div><label>Optionaler Link</label><input type="url" name="link_url" maxlength="500" placeholder="https://..."></div>
            <div><label style="display:block;margin-bottom:6px">Ziel-Plattformen</label><div>{target_checks}</div></div>
            <div><button class="btn btn-primary" type="submit">🚀 News veröffentlichen</button></div>
          </form>
        </div>

        <div class="card">
          <h2 style="margin-top:0;">📋 Veröffentlichte lokale News ({len(data.get('local_items') or [])})</h2>
          <div class="table-wrap"><table>
            <thead><tr><th>Titel &amp; Inhalt</th><th>Ziel-Plattformen</th><th>Status</th><th>Aktionen</th></tr></thead>
            <tbody>{local_rows or '<tr><td colspan="4" style="color:#64748b">Noch keine News erstellt.</td></tr>'}</tbody>
          </table></div>
        </div>

        <div class="card">
          <h2 style="margin-top:0;">📥 Globales SAL-Suite News-Board (empfangen über Lizenz-Server)</h2>
          <div class="table-wrap"><table>
            <thead><tr><th>Meldung</th><th>Ziel-Bereiche</th><th>Datum</th></tr></thead>
            <tbody>{recv_rows or '<tr><td colspan="3" style="color:#64748b">Aktuell keine globalen News empfangen.</td></tr>'}</tbody>
          </table></div>
        </div>
        """
        return render_page(request, "news-center", "News-Zentrale", "Steuere Plattform-News, Artist-News und empfangene SAL-Suite-News.", body, flash=flash, error=error)

    @app.post("/news-center/create")
    async def news_center_create(request: Request):
        actor = require_admin(request)
        if not isinstance(actor, str):
            return actor
        b = base_fn(request)
        form = await request.form()
        payload = {
            "title": str(form.get("title") or "").strip(),
            "body": str(form.get("body") or "").strip(),
            "link_url": str(form.get("link_url") or "").strip(),
            "targets": list(form.getlist("targets")),
            "distribute_global": False,
            "author": actor,
        }
        try:
            with httpx.Client(timeout=6.0, trust_env=False) as client:
                r = client.post(f"{agency_internal_url}/internal/news/create", json=payload)
                if r.status_code < 400:
                    return RedirectResponse(b + "/news-center?flash=" + quote("News veröffentlicht."), status_code=303)
        except Exception as exc:
            return RedirectResponse(b + "/news-center?error=" + quote(f"Fehler: {exc}"), status_code=303)
        return RedirectResponse(b + "/news-center?error=" + quote("Veröffentlichung fehlgeschlagen."), status_code=303)

    @app.post("/news-center/toggle")
    def news_center_toggle(request: Request, item_id: int = Form(...)):
        actor = require_admin(request)
        if not isinstance(actor, str):
            return actor
        b = base_fn(request)
        try:
            with httpx.Client(timeout=4.0, trust_env=False) as client:
                client.post(f"{agency_internal_url}/internal/news/toggle", json={"id": item_id})
        except Exception:
            pass
        return RedirectResponse(b + "/news-center?flash=" + quote("News-Status aktualisiert."), status_code=303)

    @app.post("/news-center/delete")
    def news_center_delete(request: Request, item_id: int = Form(...)):
        actor = require_admin(request)
        if not isinstance(actor, str):
            return actor
        b = base_fn(request)
        try:
            with httpx.Client(timeout=4.0, trust_env=False) as client:
                client.post(f"{agency_internal_url}/internal/news/delete", json={"id": item_id})
        except Exception:
            pass
        return RedirectResponse(b + "/news-center?flash=" + quote("News gelöscht."), status_code=303)
