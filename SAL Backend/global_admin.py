"""Explicit administrator provisioning across the Suite's local PostgreSQL databases."""
import os
import re
import secrets
from contextlib import ExitStack
from html import escape
import bcrypt
import jwt
import psycopg
import time
from fastapi import Request, HTTPException, Form
from fastapi.responses import RedirectResponse
from psycopg.rows import dict_row

# Database, identity table, login column, promotion, binding and insert statement.
SITES = {
 "agency":("users","username","role='admin'",None,
    """INSERT INTO users(username,password_hash,role,department,allowed_views,allowed_groups,email_verified)
       VALUES(%s,%s,'admin','','home,news,artists,cloud','',true) RETURNING id"""),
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
            rows=db.execute(f"SELECT id,{column} AS login FROM {table} WHERE lower({column})=lower(%s) FOR UPDATE",(name,)).fetchall()
            if len(rows)>1:
                raise HTTPException(409,"Mehrdeutige Zuordnung: "+site)
            found[site]=rows[0]["id"] if rows else 0
            if binding:
                if isinstance(binding,str):
                    links=db.execute(f"SELECT id,{binding} AS subject FROM {table} WHERE id=%s OR {binding}=%s",
                                     (found[site],str(found["agency"]))).fetchall()
                else:
                    link,subject,local=binding
                    links=db.execute(f"SELECT {local} AS id,{subject} AS subject FROM {link} WHERE {local}=%s OR {subject}=%s",
                                     (found[site],found["agency"])).fetchall()
                for row in links:
                    if row["subject"] and (str(row["subject"])!=str(found["agency"]) or row["id"]!=found[site]):
                        raise HTTPException(409,"Abweichende SSO-Verknüpfung: "+site)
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
                # Local sign-in uses SSO. Do not copy the SSO password into local services.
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
                return RedirectResponse(b+"/users?flash=Globale+Adminrechte+gespeichert",303)
            found=provision(name)
        except jwt.InvalidTokenError:
            raise HTTPException(403,"Vorschau abgelaufen")
        except psycopg.Error:
            raise HTTPException(503,"Plattform-Datenbank nicht verfügbar oder Schema abweichend. Konten erneut prüfen.")
        ticket=jwt.encode(dict(actor=actor,name=name,ids=found,aud="sal-global-admin",exp=int(time.time())+300),secret,algorithm="HS256")
        rows="".join(f'<tr><td>{site}</td><td>{("Konto #"+str(uid)+" verknüpfen und zum Admin machen") if uid else "Neu erstellen"}</td></tr>' for site,uid in found.items())
        pw='' if found["agency"] else '<label>Neues SSO-Passwort<input type="password" name="password" required minlength="12" autocomplete="new-password"></label>'
        body=f"""<div class="card"><h2>{escape(name)}</h2><p>Agency ist das SSO-Konto, auch für Backend, Artist und Cloud. Vorhandene lokale Zugänge behalten ihre Passwörter.</p>
         <table>{rows}</table><form method="post" action="{b}/users/global-admin">
         <input type="hidden" name="ticket" value="{ticket}"><input type="hidden" name="name" value="{escape(name)}">{pw}
         <label><input type="checkbox" name="confirm" required> Ich habe die Identitäten geprüft und bestätige die Verknüpfung und Adminrechte für alle genannten Konten.</label>
         <button class="btn btn-primary">Globale Adminrechte vergeben</button></form></div>"""
        return render(request,"users","Globaler Administrator","Konten prüfen",body)
