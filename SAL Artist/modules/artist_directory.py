from html import escape
from fastapi import HTTPException, Request, Form
from fastapi.responses import RedirectResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from artist_engine import SessionLocal, Artist, User, list_db_artists


def visible(user):
    if not SessionLocal:
        return []
    if user.get("role") == "admin":
        return list_db_artists(force=True)
    with SessionLocal() as db:
        return [dict(row) for row in db.execute(text("""
            SELECT DISTINCT a.id,a.name FROM agency_artists a
            JOIN users u ON u.username=:name
            WHERE EXISTS (SELECT 1 FROM agency_website_news_accounts x WHERE x.artist_id=a.id AND x.user_id=u.id)
            OR EXISTS (SELECT 1 FROM agency_artist_managers x WHERE x.artist_id=a.id AND x.user_id=u.id)
            OR EXISTS (SELECT 1 FROM agency_artist_manager_groups g JOIN permission_group_members m ON m.group_id=g.group_id
                       WHERE m.user_id=u.id AND g.artist_id=a.id)
        """),dict(name=user["username"])).mappings()]


def panel(base):
    with SessionLocal() as db:
        users = db.query(User.id,User.username).order_by(User.username).all()
        artists = db.query(Artist).order_by(Artist.name).all()
        owners = dict(db.execute(text("SELECT artist_id,user_id FROM agency_website_news_accounts")).all())
        managers = db.execute(text("SELECT artist_id,user_id FROM agency_artist_managers")).all()
        def form(a):
            key = a.id if a else 0
            name = escape(a.name) if a else ""
            def choices(selected):
                return ''.join(f'<option value="{uid}" {"selected" if uid in selected else ""}>{escape(n)}</option>' for uid,n in users)
            remove = '<button class="btn btn-danger" name="remove" value="1" onclick="return confirm(\'Künstler endgültig löschen?\')">Löschen</button>' if a else ''
            return f"""<form method="post" action="{base}/artist-admin/{key}" style="display:grid;gap:12px">
              <label>Name<input name="name" required maxlength="160" value="{name}"></label>
              <label>Account<select name="owner"><option value="0">Nicht zugewiesen</option>{choices([owners.get(key)])}</select></label>
              <label>Manager (Mehrfachauswahl)<select multiple name="managers">{choices([uid for aid,uid in managers if aid==key])}</select></label>
              <button class="btn btn-primary">Speichern</button>{remove}</form>"""
        names = dict(users)
        rows = ""
        for a in artists:
            assigned = ', '.join(names[uid] for aid,uid in managers if aid==a.id and uid in names)
            rows += f"""<tr><td>{escape(a.name)}</td><td>{escape(names.get(owners.get(a.id),'–'))}</td><td>{escape(assigned)}</td>
            <td><details><summary class="btn">Bearbeiten</summary>{form(a)}</details></td></tr>"""
        return f"""<div class="card"><h2>Agency · Künstlerverwaltung</h2>
        <details><summary class="btn btn-primary">+ Künstler erstellen</summary>{form(None)}</details>
        <input type="search" placeholder="Künstler, Account, Manager" oninput="for(const row of document.querySelectorAll('#artists-admin tr'))row.hidden=!Array.from(row.cells).slice(0,3).some(c=>c.textContent.toLowerCase().includes(this.value.toLowerCase()))">
        <div class="table-wrap"><table><thead><tr><th>Name</th><th>Account</th><th>Manager</th><th>Aktion</th></tr></thead><tbody id="artists-admin">{rows}</tbody></table></div></div>"""


def install(app,current,base):
    @app.post("/artist-admin/{key}")
    def change(request:Request,key:int,name:str=Form(max_length=160),owner:int=Form(0),
               managers:list[int]=Form([]),remove:bool=Form(False)):
        if (current(request) or {}).get("role")!="admin" or request.headers.get("sec-fetch-site")=="cross-site":
            raise HTTPException(403)
        if not name.strip() or not SessionLocal:
            raise HTTPException(422)
        try:
            with SessionLocal.begin() as db:
                artist=db.get(Artist,key) if key else Artist(name=name.strip())
                if not artist:
                    raise HTTPException(404)
                if remove and key:
                    if db.execute(text("SELECT 1 FROM agency_artist_shop_orders WHERE artist_id=:id"),{"id":key}).first():
                        raise HTTPException(409,"Künstler mit Bestellungen können nicht gelöscht werden.")
                    db.delete(artist)
                else:
                    artist.name=name.strip()
                    db.add(artist)
                    db.flush()
                    for table,ids in (("agency_website_news_accounts",[owner] if owner else []),
                                      ("agency_artist_managers",set(managers))):
                        db.execute(text(f"DELETE FROM {table} WHERE artist_id=:id"),dict(id=artist.id))
                        for uid in ids:
                            if not db.get(User,uid):
                                raise HTTPException(422)
                            db.execute(text(f"INSERT INTO {table}(artist_id,user_id) VALUES(:id,:uid)"),dict(id=artist.id,uid=uid))
        except IntegrityError:
            raise HTTPException(409,"Name bereits vergeben oder abhängige Daten vorhanden.")
        list_db_artists(force=True)
        return RedirectResponse(base(request)+"/",303)
