"""Explicit administrator provisioning & global SSO rights management across SAL Suite."""
import os
import re
import secrets
from contextlib import ExitStack
from html import escape
import bcrypt
import jwt
import psycopg
import time
from urllib.parse import quote
from fastapi import Request, HTTPException, Form
from fastapi.responses import HTMLResponse, RedirectResponse
from psycopg.rows import dict_row

# Database, identity table, login column, promotion, binding and insert statement.
SITES = {
 "agency":("users","username","role='admin'",None,
    """INSERT INTO users(username,password_hash,role,department,allowed_views,allowed_groups,email_verified)
       VALUES(%s,%s,'admin','','home,news,artists,cloud,videos,music,social,chat,git,wiki,backend','',true) RETURNING id"""),
 "sal_videos":("users","username","is_admin=1",("agency_accounts","agency_user_id","video_user_id"),
    "INSERT INTO users(username,password_hash,status,is_admin) VALUES(%s,%s,'active',1) RETURNING id"),
 "salmusic":("users","username","role='admin'",("agency_user_links","agency_user_id","music_user_id"),
    "INSERT INTO users(username,password_hash,role,status,created_at) VALUES(%s,%s,'admin','active',now()) RETURNING id"),
 "salsocial":("users","username","is_admin=true",("suite_account_links","suite_user_id","social_user_id"),
    """INSERT INTO users(username,password_hash,nickname,display_name,age,city,plz_prefix,status,is_admin,created_at)
       SELECT n,p,n,n,25,'','','active',true,to_char(now(),'DD.MM.YYYY') FROM (VALUES(%s::text,%s::text)) t(n,p) RETURNING id"""),
 "salchat":("accounts","name","is_admin=true","suite_subject",
    "INSERT INTO accounts(name,password_hash,is_admin) VALUES(%s,%s,true) RETURNING id"),
 "salgit":("git_users","username","role='admin'","sso_sub",
    """INSERT INTO git_users(username,password_hash,role,status,display_name,email,api_token,sso_sub,bio,location,website,company,github_handle,avatar_file,cover_file,created_at)
       VALUES(%s,%s,'admin','active','','','','','','','','','','','',now()) RETURNING id""")
}

SSO_RIGHT_SCOPES = [
    ("home", "Startseite / Portal"),
    ("news", "News-Zentrale"),
    ("artists", "SAL Artist"),
    ("cloud", "SAL Cloud"),
    ("videos", "SAL Videos"),
    ("music", "SAL Music"),
    ("social", "SAL Social"),
    ("chat", "SAL Chat"),
    ("git", "SAL Git"),
    ("wiki", "SAL Wiki"),
    ("backend", "SAL Backend"),
]


def provision(name, expected=None, password=""):
    with ExitStack() as stack:
        connections={}
        found={}
        for site,(table,column,_,binding,_) in SITES.items():
            db=stack.enter_context(psycopg.connect(os.environ["SAL_ADMIN_DSN"],dbname=site,
                 connect_timeout=4,row_factory=dict_row))
            connections[site]=db
            db.execute("SET LOCAL lock_timeout='3s'")
            if expected is not None:
                db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",("global-admin:"+name.lower(),))
            found[site]=0
            # 1. SSO-Verknüpfung hat immer Vorrang (auch wenn der lokale Benutzername abweicht)
            if binding and found.get("agency"):
                if isinstance(binding,str):
                    linked=db.execute(f"SELECT id FROM {table} WHERE {binding}=%s FOR UPDATE",(str(found["agency"]),)).fetchone()
                else:
                    link,subject,local=binding
                    linked=db.execute(f"SELECT {local} AS id FROM {link} WHERE {subject}=%s",(found["agency"],)).fetchone()
                if linked and linked["id"]:
                    found[site]=int(linked["id"])
            # 2. Fallback: Matching über Benutzername, falls noch keine SSO-Verknüpfung existiert
            if not found[site]:
                rows=db.execute(f"SELECT id,{column} AS login FROM {table} WHERE lower({column})=lower(%s) FOR UPDATE",(name,)).fetchall()
                if len(rows)>1:
                    raise HTTPException(409,"Mehrdeutige Zuordnung: "+site)
                found[site]=rows[0]["id"] if rows else 0
                if binding and found[site] and found.get("agency"):
                    if isinstance(binding,str):
                        existing=db.execute(f"SELECT {binding} AS subject FROM {table} WHERE id=%s",(found[site],)).fetchone()
                        if existing and existing["subject"] and str(existing["subject"])!=str(found["agency"]):
                            raise HTTPException(409,f"Konto '{name}' in {site} ist bereits mit einem anderen SSO-Konto (#{existing['subject']}) verknüpft.")
                    else:
                        link,subject,local=binding
                        existing=db.execute(f"SELECT {subject} AS subject FROM {link} WHERE {local}=%s",(found[site],)).fetchone()
                        if existing and existing["subject"] and str(existing["subject"])!=str(found["agency"]):
                            raise HTTPException(409,f"Konto '{name}' in {site} ist bereits mit einem anderen SSO-Konto (#{existing['subject']}) verknüpft.")
        if expected is None:
            return found
        if found!=expected:
            raise HTTPException(409,"Konten haben sich geändert. Vorschau erneut öffnen.")
        if not found["agency"] and not 12<=len(password.encode())<=72:
            raise HTTPException(422,"SSO-Passwort: 12 bis 72 Bytes.")
        for site,(table,_,promotion,binding,insert) in SITES.items():
            db=connections[site]
            if found[site]:
                db.execute(f"UPDATE {table} SET {promotion} WHERE id=%s",(found[site],))
            else:
                hashed=bcrypt.hashpw((password if site=="agency" else secrets.token_urlsafe(36)).encode(),bcrypt.gensalt()).decode()
                found[site]=db.execute(insert,(name,hashed)).fetchone()["id"]
            if isinstance(binding,str):
                db.execute(f"UPDATE {table} SET {binding}=%s WHERE id=%s",(str(found["agency"]),found[site]))
            elif binding:
                link,subject,local=binding
                db.execute(f"INSERT INTO {link}({subject},{local}) VALUES(%s,%s) ON CONFLICT ({subject}) DO NOTHING",
                           (found["agency"],found[site]))
        return found


def install(app,require_admin,render,base,secret):
    @app.get("/members/sso-rights", response_class=HTMLResponse)
    def sso_rights_page(request: Request, flash: str = "", error: str = ""):
        actor = require_admin(request)
        if not isinstance(actor, str):
            return actor
        b = base(request)
        sso_users = []
        db_err = ""
        try:
            with psycopg.connect(os.environ["SAL_ADMIN_DSN"], dbname="agency", connect_timeout=4, row_factory=dict_row) as db:
                sso_users = db.execute(
                    "SELECT id, username, role, department, allowed_views, email_verified FROM users ORDER BY (role='admin') DESC, username ASC"
                ).fetchall()
        except Exception as exc:
            db_err = str(exc)

        rows_html = ""
        for u in sso_users:
            uid = int(u["id"])
            uname = str(u["username"] or "")
            role = str(u["role"] or "user")
            cur_views = {x.strip().lower() for x in str(u["allowed_views"] or "").split(",") if x.strip()}
            checks = "".join(
                f'<label style="display:inline-flex;align-items:center;gap:4px;margin-right:10px;font-size:12px;">'
                f'<input type="checkbox" name="views" value="{escape(code)}" {"checked" if code in cur_views else ""} style="width:auto;">{escape(lbl)}</label>'
                for code, lbl in SSO_RIGHT_SCOPES
            )
            role_opts = "".join(
                f'<option value="{r}" {"selected" if role == r else ""}>{r}</option>'
                for r in ("admin", "edit", "user")
            )
            rows_html += f"""
            <tr>
              <td><strong>{escape(uname)}</strong><br><small style="color:#64748b;">SSO-ID #{uid}</small></td>
              <td><span class="badge {'badge-ok' if role=='admin' else 'badge-info'}">{escape(role)}</span></td>
              <td>
                <form method="post" action="{b}/members/sso-rights/update" style="display:flex;flex-direction:column;gap:8px;">
                  <input type="hidden" name="user_id" value="{uid}">
                  <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                    <select name="role" style="width:120px;">{role_opts}</select>
                    <button class="btn btn-sm btn-primary" type="submit">💾 SSO-Rechte speichern</button>
                  </div>
                  <div style="display:flex;flex-wrap:wrap;gap:4px;">{checks}</div>
                </form>
              </td>
              <td>
                <form method="post" action="{b}/users/global-admin" style="margin:0;">
                  <input type="hidden" name="name" value="{escape(uname)}">
                  <button class="btn btn-sm" type="submit">🛡️ Auf alle Plattformen als Admin</button>
                </form>
              </td>
            </tr>"""

        err_box = f'<div class="alert alert-err">SSO-Datenbank nicht erreichbar: {escape(db_err)}</div>' if db_err else ""
        body = f"""
        {err_box}
        <div class="card">
          <h2 style="margin-top:0;">🛡️ Globalen Administrator über SSO anlegen / befördern</h2>
          <p style="color:#475569;margin-top:0;">SAL SSO (<code>agency.users</code>) ist die zentrale Identitätsquelle. Hier angelegte oder beförderte globale Administratoren werden automatisch in SSO sowie auf allen Plattformen (Videos, Music, Social, Chat, Git, Backend) verknüpft und berechtigt.</p>
          <form method="post" action="{b}/users/global-admin" style="display:flex;gap:10px;flex-wrap:wrap;align-items:end;">
            <div><label>Benutzername (SSO)</label><input type="text" name="name" required pattern="[a-zA-Z0-9_.-]{{3,48}}" placeholder="z. B. sandro"></div>
            <div><button class="btn btn-primary" type="submit">🔍 Vorschau &amp; Global-Admin einrichten</button></div>
          </form>
        </div>

        <div class="card">
          <h2 style="margin-top:0;">🔐 Globale SSO-Rechteverwaltung ({len(sso_users)} Konten)</h2>
          <p style="color:#475569;margin-top:0;">Steuere zentral über SSO die Rolle und freigegebenen Plattform-Bereiche jedes Benutzers. Channel- &amp; Künstler-Verknüpfungen findest du im Menüpunkt <a href="{b}/links">🔗 Verknüpfungen &amp; Channels</a>.</p>
          <div class="table-wrap"><table>
            <thead><tr><th>SSO-Benutzer</th><th>Rolle</th><th>Globale Rechte &amp; Plattform-Freigaben</th><th>Global-Admin-Sync</th></tr></thead>
            <tbody>{rows_html or '<tr><td colspan="4" style="color:#64748b;">Keine SSO-Benutzer gefunden.</td></tr>'}</tbody>
          </table></div>
        </div>
        """
        return render(request, "sso-rights", "Globale Admins & SSO-Rechte", "Zentrale Benutzer-, Rollen- und Rechteverwaltung über SAL SSO.", body, flash=flash, error=error)

    @app.post("/members/sso-rights/update")
    async def sso_rights_update(request: Request):
        actor = require_admin(request)
        if not isinstance(actor, str):
            return actor
        b = base(request)
        form = await request.form()
        uid = int(form.get("user_id") or 0)
        role = str(form.get("role") or "user").strip().lower()
        if role not in {"admin", "edit", "user"} or not uid:
            return RedirectResponse(b + "/members/sso-rights?error=" + quote("Ungültige Eingabe."), status_code=303)
        allowed_codes = {c for c, _ in SSO_RIGHT_SCOPES}
        views = [v for v in form.getlist("views") if v in allowed_codes]
        views_str = ",".join(views)
        try:
            with psycopg.connect(os.environ["SAL_ADMIN_DSN"], dbname="agency", connect_timeout=4) as db:
                db.execute("UPDATE users SET role=%s, allowed_views=%s WHERE id=%s", (role, views_str, uid))
                db.commit()
            return RedirectResponse(b + "/members/sso-rights?flash=" + quote("Globale SSO-Rechte gespeichert."), status_code=303)
        except Exception as exc:
            return RedirectResponse(b + "/members/sso-rights?error=" + quote(f"Fehler: {exc}"), status_code=303)

    @app.post("/users/global-admin")
    def global_admin(request:Request,name:str=Form(...),ticket:str=Form(""),password:str=Form(""),confirm:bool=Form(False)):
        actor=require_admin(request)
        if not isinstance(actor,str):
            return actor
        if request.headers.get("sec-fetch-site") not in (None,"same-origin"):
            raise HTTPException(403)
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{3,48}",name):
            raise HTTPException(422,"Benutzername prüfen")
        b=base(request)
        try:
            if ticket:
                data=jwt.decode(ticket,secret,algorithms=["HS256"],audience="sal-global-admin")
                if not confirm or data["actor"]!=actor or data["name"]!=name:
                    raise HTTPException(403)
                provision(name,data["ids"],password)
                return RedirectResponse(b+"/members/sso-rights?flash=Globale+Adminrechte+gespeichert",303)
            found=provision(name)
        except HTTPException as exc:
            return RedirectResponse(b + "/members/sso-rights?error=" + quote(str(exc.detail or "Fehler")), status_code=303)
        except jwt.InvalidTokenError:
            return RedirectResponse(b + "/members/sso-rights?error=" + quote("Vorschau abgelaufen. Bitte erneut öffnen."), status_code=303)
        except psycopg.Error as exc:
            return RedirectResponse(b + "/members/sso-rights?error=" + quote(f"Plattform-Datenbank nicht verfügbar: {exc}"), status_code=303)
        ticket=jwt.encode(dict(actor=actor,name=name,ids=found,aud="sal-global-admin",exp=int(time.time())+300),secret,algorithm="HS256")
        rows="".join(f'<tr><td>{site}</td><td>{("Konto #"+str(uid)+" verknüpfen und zum Admin machen") if uid else "Neu erstellen"}</td></tr>' for site,uid in found.items())
        pw='' if found["agency"] else '<label>Neues SSO-Passwort<input type="password" name="password" required minlength="12" autocomplete="new-password"></label>'
        body=f"""<div class="card"><h2>{escape(name)}</h2><p>Agency ist das SSO-Konto, auch für Backend, Artist und Cloud. Vorhandene lokale Zugänge behalten ihre Passwörter.</p>
         <table>{rows}</table><form method="post" action="{b}/users/global-admin">
         <input type="hidden" name="ticket" value="{ticket}"><input type="hidden" name="name" value="{escape(name)}">{pw}
         <label><input type="checkbox" name="confirm" required> Ich habe die Identitäten geprüft und bestätige die Verknüpfung und Adminrechte für alle genannten Konten.</label>
         <button class="btn btn-primary">Globale Adminrechte vergeben</button></form></div>"""
        return render(request,"sso-rights","Globaler Administrator","Konten prüfen",body)
