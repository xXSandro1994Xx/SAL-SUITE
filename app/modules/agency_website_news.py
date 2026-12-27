import re
import os
from datetime import datetime, timezone
from html import unescape
from types import SimpleNamespace
from urllib.parse import urlencode

from fastapi import Request, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from sqlalchemy import text, Boolean, Column, DateTime, ForeignKey, Integer, LargeBinary, String, Text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import deferred
from modules.cloud import CLOUD_DIR, user_has_cloud_access

from modules.agency_artist_website import (
    CONTENT_LIMIT, SLUG, e, formatted_html, formatting_editor, https_link, slug_base,
)


MANAGE = "/agency/website-news"
PAGE_SIZE = 24


def excerpt_for(body):
    text = " ".join(unescape(re.sub(r"<[^>]*>", " ", body)).split())
    return text if len(text) <= 240 else text[:237].rstrip() + "…"


def manage_url(**params):
    return MANAGE + ("?" + urlencode({k: v for k, v in params.items() if v is not None}) if params else "")


def install_website_news(app, base, get_db, account, admin, portal_page, User, Artist, ArtistWebsite,
                         published_site, prepare_image, render_public, workspace):
    class NewsAccount(base):
        __tablename__ = "agency_website_news_accounts"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        user_id = Column(Integer, ForeignKey(User.id, ondelete="CASCADE"), nullable=False, index=True)

    class ArtistManager(base):
        __tablename__ = "agency_artist_managers"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        user_id = Column(Integer, ForeignKey(User.id, ondelete="CASCADE"), primary_key=True)

    class ArtistManagerGroup(base):
        __tablename__ = "agency_artist_manager_groups"
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True)
        group_id = Column(Integer, ForeignKey("permission_groups.id", ondelete="CASCADE"), primary_key=True)

    class NewsPost(base):
        __tablename__ = "agency_website_news_posts"
        id = Column(Integer, primary_key=True)
        owner_id = Column(Integer, ForeignKey(Artist.id, ondelete="SET NULL"), nullable=True, index=True)
        slug = Column(String(80), nullable=False, unique=True)
        title = Column(String(160), nullable=False)
        excerpt = Column(String(320), nullable=False, default="")
        body = Column(Text, nullable=False)
        seo_title = Column(String(160), nullable=False, default="")
        seo_description = Column(String(500), nullable=False, default="")
        canonical_url = Column(String(2048), nullable=False, default="")
        central = Column(Boolean, nullable=False, default=False)
        priority = Column(Boolean, nullable=False, default=False)
        show_on_home = Column(Boolean, nullable=False, default=False)
        published = Column(Boolean, nullable=False, default=False)
        published_at = Column(DateTime(timezone=True), nullable=True)
        has_image = Column(Boolean, nullable=False, default=False)
        image_alt = Column(String(240), nullable=False, default="")
        image = deferred(Column(LargeBinary))

    class NewsSlug(base):
        __tablename__ = "agency_website_news_slugs"
        slug = Column(String(80), primary_key=True)
        post_id = Column(Integer, ForeignKey(NewsPost.id, ondelete="CASCADE"), nullable=False)

    class NewsCloudImage(base):
        __tablename__ = "agency_news_cloud_images"
        post_id = Column(Integer, ForeignKey(NewsPost.id, ondelete="CASCADE"), primary_key=True)
        item_id = Column(Integer, ForeignKey("cloud_items.id"), nullable=False, index=True)

    class InternalNews(base):
        __tablename__ = "agency_internal_news"
        post_id = Column(Integer, ForeignKey(NewsPost.id, ondelete="CASCADE"), primary_key=True)

    class NewsAudience(base):
        __tablename__ = "agency_website_news_audiences"
        post_id = Column(Integer, ForeignKey(NewsPost.id, ondelete="CASCADE"), primary_key=True)
        audience = Column(String(80), primary_key=True)

    class NewsFrontPage(base):
        __tablename__ = "agency_website_news_front_pages"
        post_id = Column(Integer, ForeignKey(NewsPost.id, ondelete="CASCADE"), primary_key=True)
        page = Column(String(24), primary_key=True)

    class NewsTarget(base):
        __tablename__ = "agency_website_news_targets"
        post_id = Column(Integer, ForeignKey(NewsPost.id, ondelete="CASCADE"), primary_key=True)
        artist_id = Column(Integer, ForeignKey(Artist.id, ondelete="CASCADE"), primary_key=True, index=True)

    def artist_access(db, user, artist_id=None):
        accounts = db.query(NewsAccount).filter_by(user_id=user.id)
        managers = db.query(ArtistManager).filter_by(user_id=user.id)
        membership = base.metadata.tables["permission_group_members"]
        groups = db.query(ArtistManagerGroup).join(membership, membership.c.group_id == ArtistManagerGroup.group_id).filter(membership.c.user_id == user.id)
        if artist_id is not None:
            accounts = accounts.filter_by(artist_id=artist_id)
            managers = managers.filter_by(artist_id=artist_id)
            groups = groups.filter(ArtistManagerGroup.artist_id == artist_id)
        return accounts.first() is not None or managers.first() is not None or groups.first() is not None

    def news_link(db, user, artist_id=None):
        if user.role != "admin" and not artist_access(db, user, artist_id):
            return ""
        return f'<p><a href="{e(manage_url(artist_id=artist_id))}">Website-News verwalten</a></p>'

    def require_context(db, user, artist_id):
        if user.role != "admin" and (artist_id is None or not artist_access(db, user, artist_id)):
            raise HTTPException(403)
        if artist_id is not None and db.get(Artist, artist_id) is None:
            raise HTTPException(404)

    def targets_for(db, post):
        return {target.artist_id for target in db.query(NewsTarget).filter_by(post_id=post.id)}

    def audiences_for(db, post):
        return {entry.audience for entry in db.query(NewsAudience).filter_by(post_id=post.id)} if getattr(post, "id", None) else set()

    def front_pages_for(db, post):
        return {entry.page for entry in db.query(NewsFrontPage).filter_by(post_id=post.id)} if getattr(post, "id", None) else set()

    def editable_post(db, user, artist_id, post_id, *, lock=False):
        query = db.query(NewsPost).filter_by(id=post_id)
        post = (query.with_for_update() if lock else query).first()
        if post is None:
            raise HTTPException(404)
        targets = targets_for(db, post)
        if user.role != "admin" and (post.owner_id != artist_id or post.central or db.get(InternalNews, post.id) or targets - {artist_id}):
            raise HTTPException(403)
        return post, targets

    def artist_choices(db):
        return db.query(Artist, ArtistWebsite).outerjoin(
            ArtistWebsite, Artist.id == ArtistWebsite.artist_id,
        ).order_by(Artist.name, Artist.id).all()

    def account_settings(db):
        users = db.query(User).filter(User.role != "admin").order_by(User.username).all()
        accounts = {entry.artist_id: entry.user_id for entry in db.query(NewsAccount)}
        rows = []
        group_table = base.metadata.tables["permission_groups"]
        groups = db.execute(group_table.select().order_by(group_table.c.name)).all()
        for artist, _ in artist_choices(db):
            options = ['<option value="0">Kein Künstlerkonto</option>']
            for user in users:
                selected = " selected" if accounts.get(artist.id) == user.id else ""
                options.append(f'<option value="{user.id}"{selected}>{e(user.username)}</option>')
            rows.append(
                f'<form action="{MANAGE}/konten/{artist.id}" method="post">'
                f'<label>{e(artist.name)}<select name="user_id">{"".join(options)}</select></label>'
                '<button>Konto zuordnen</button></form>'
            )
            manager_ids = {entry.user_id for entry in db.query(ArtistManager).filter_by(artist_id=artist.id)}
            group_ids = {entry.group_id for entry in db.query(ArtistManagerGroup).filter_by(artist_id=artist.id)}
            user_options = ''.join(f'<label class="check"><input type="checkbox" name="manager_ids" value="{u.id}" {"checked" if u.id in manager_ids else ""}> {e(u.username)}</label>' for u in users)
            group_options = ''.join(f'<label class="check"><input type="checkbox" name="group_ids" value="{g.id}" {"checked" if g.id in group_ids else ""}> {e(g.name)}</label>' for g in groups)
            rows.append(f'<form action="{MANAGE}/manager/{artist.id}" method="post"><strong>{e(artist.name)} · Verwaltung</strong><fieldset><legend>Manager</legend>{user_options or "Keine Benutzer vorhanden."}</fieldset><fieldset><legend>Gruppen</legend>{group_options or "Keine Gruppen vorhanden."}</fieldset><button>Zuordnung speichern</button></form>')
        return ('<details><summary>Künstlerkonten zuordnen</summary>'
                '<p>Zugeordnete Konten können News und Musik ihrer Künstlerwebsite verwalten.</p>'
                + "".join(rows) + "</details>")

    @app.post(MANAGE + "/manager/{artist_id}")
    def assign_managers(artist_id: int, manager_ids: list[int] = Form([]), group_ids: list[int] = Form([]),
                        db=Depends(get_db), user=Depends(admin)):
        if db.query(Artist).filter_by(id=artist_id).with_for_update().first() is None:
            raise HTTPException(404)
        manager_ids, group_ids = set(manager_ids), set(group_ids)
        group_table = base.metadata.tables["permission_groups"]
        if manager_ids and db.query(User).filter(User.id.in_(manager_ids), User.role != "admin").count() != len(manager_ids):
            raise HTTPException(422, "Ungültiger Benutzer.")
        if group_ids and len(db.execute(group_table.select().where(group_table.c.id.in_(group_ids))).all()) != len(group_ids):
            raise HTTPException(422, "Ungültige Gruppe.")
        db.query(ArtistManager).filter_by(artist_id=artist_id).delete(synchronize_session=False)
        db.query(ArtistManagerGroup).filter_by(artist_id=artist_id).delete(synchronize_session=False)
        db.add_all(ArtistManager(artist_id=artist_id, user_id=uid) for uid in manager_ids)
        db.add_all(ArtistManagerGroup(artist_id=artist_id, group_id=gid) for gid in group_ids)
        db.commit()
        return RedirectResponse(manage_url(notice="Künstlerzuordnung gespeichert."), status_code=303)

    @app.post(MANAGE + "/konten/{artist_id}")
    def assign_account(artist_id: int, user_id: int = Form(..., ge=0), db=Depends(get_db), user=Depends(admin)):
        if db.query(Artist).filter_by(id=artist_id).with_for_update().first() is None:
            raise HTTPException(404)
        target = db.get(User, user_id) if user_id else None
        if user_id and (target is None or target.role == "admin"):
            raise HTTPException(422, "Bitte ein gültiges Künstlerkonto auswählen.")
        entry = db.get(NewsAccount, artist_id)
        if target:
            entry = entry or NewsAccount(artist_id=artist_id)
            entry.user_id = target.id
            db.add(entry)
        elif entry:
            db.delete(entry)
        db.commit()
        return RedirectResponse(manage_url(notice="Künstlerkonto gespeichert."), status_code=303)

    def checkbox(name, label, checked, value="true"):
        state = " checked" if checked else ""
        return f'<label class="check"><input name="{name}" type="checkbox" value="{value}"{state}> {e(label)}</label>'

    def news_form(db, user, artist_id, post_id, values, targets, notice):
        def field(name, label, limit, kind="text", required=False):
            return (f'<label>{label}<input type="{kind}" name="{name}" maxlength="{limit}" '
                    f'value="{e(getattr(values, name, ""))}"{" required" if required else ""}></label>')

        locations = ""
        if user.role == "admin":
            front_pages = front_pages_for(db, values)
            audiences = audiences_for(db, values)
            options = [checkbox("front_pages", "SAL Agency", "agency" in front_pages or (not front_pages and getattr(values, "central", False)), "agency"),
                       checkbox("front_pages", "SAL Record", "record" in front_pages, "record")]
            for artist, site in artist_choices(db):
                destination = f"/@{site.slug}/news" if site and site.published else "Website noch unveröffentlicht"
                options.append(checkbox("targets", f"{artist.name} · {destination}", artist.id in targets, artist.id))
            group_table = base.metadata.tables["permission_groups"]
            groups = db.execute(group_table.select().order_by(group_table.c.name)).all()
            audience_options = [checkbox("audiences", "Alle im Backend", "all" in audiences, "all"),
                                checkbox("audiences", "Admins", "role:admin" in audiences, "role:admin"),
                                checkbox("audiences", "Mitarbeiter / Member", "role:user" in audiences, "role:user"),
                                checkbox("audiences", "Redaktion / Entwickler", "role:edit" in audiences, "role:edit")]
            audience_options.extend(checkbox("audiences", f"Gruppe: {group.name}", f"group:{group.id}" in audiences, f"group:{group.id}") for group in groups)
            locations = ('<fieldset><legend>Öffentliche Veröffentlichungsziele</legend>' + "".join(options) + '</fieldset>'
                         + '<fieldset><legend>Backend-Empfänger</legend>' + "".join(audience_options) + '</fieldset>'
                         + '<fieldset><legend>Hervorhebung</legend>'
                         + checkbox("priority", "Priorität: oben anheften", getattr(values, "priority", False))
                         + checkbox("show_on_home", "Hinweis auf der Startseite einblenden", getattr(values, "show_on_home", False))
                         + '</fieldset>')
        image = ('<label>Beitragsbild für die Übersicht (JPG, PNG oder WebP)'
                 '<input type="file" name="cover" accept="image/jpeg,image/png,image/webp" data-cloud-reference="cloud_cover_id"></label>'
                 '<p>Ein ausgewähltes Mediathek-Bild wird mit dem Beitrag verknüpft und beim Veröffentlichen öffentlich sichtbar.</p>'
                 + field("image_alt", "Alternativtext zum Beitragsbild", 240))
        if getattr(values, "has_image", False):
            image += checkbox("remove_image", "Gespeichertes Beitragsbild entfernen", False)
        meta = (field("seo_title", "SEO-Titel", 160) + field("seo_description", "Meta-Beschreibung", 500)
                + field("canonical_url", "Kanonische URL (optional)", 2048, "url"))
        action = e(manage_url(artist_id=artist_id, post_id=post_id))
        back = e(manage_url(artist_id=artist_id))
        body = (
            f'<p><a class="btn btn-secondary" href="{back}">Zur Beitragsübersicht</a></p>'
            f'<form method="post" enctype="multipart/form-data" action="{action}">'
            + field("title", "Titel", 160, required=True) + field("slug", "Permalink (URL-Name)", 80)
            + field("excerpt", "Textauszug für die Übersicht (optional)", 320)
            + image + formatting_editor(formatted_html(getattr(values, "body", "")))
            + f'<fieldset><legend>Suchmaschinen und Linkvorschau</legend>{meta}</fieldset>'
            + locations + checkbox("published", "Beitrag veröffentlichen", getattr(values, "published", False))
            + '<button>Beitrag speichern</button></form>'
        )
        return news_workspace(db, user, artist_id, "Website-News bearbeiten" if post_id else "Website-News schreiben",
                              body, notice)

    def news_workspace(db, user, artist_id, title, body, notice):
        if artist_id is not None:
            return workspace(db, user, artist_id, "news", title, body, notice)
        return portal_page(db, user, "news", title, body, notice, section="website-news")

    @app.get(MANAGE)
    def manage_news(artist_id: int | None = None, post_id: int | None = None, create: bool = False,
                    notice: str = "", db=Depends(get_db), user=Depends(account)):
        if artist_id is None and user.role != "admin":
            artists = [artist for artist in db.query(Artist).order_by(Artist.name).all()
                       if artist_access(db, user, artist.id)]
            if not artists:
                raise HTTPException(403)
            if len(artists) == 1:
                return RedirectResponse(manage_url(artist_id=artists[0].id), status_code=303)
            links = "".join(f'<a class="btn btn-secondary" href="{manage_url(artist_id=a.id)}">{e(a.name)}</a>' for a in artists)
            return news_workspace(db, user, None, "Website-News", f'<div class="agency-section-menu">{links}</div>', notice)
        require_context(db, user, artist_id)
        if post_id is not None:
            post, targets = editable_post(db, user, artist_id, post_id)
            return news_form(db, user, artist_id, post_id, post, targets, notice)
        if create:
            return news_form(db, user, artist_id, None, SimpleNamespace(), {artist_id} if artist_id else set(), notice)
        posts = db.query(NewsPost)
        if user.role != "admin":
            outside_target = db.query(NewsTarget).filter(NewsTarget.post_id == NewsPost.id,
                                                        NewsTarget.artist_id != artist_id).exists()
            posts = posts.filter(NewsPost.owner_id == artist_id, NewsPost.central.is_(False), ~outside_target, ~db.query(InternalNews).filter(InternalNews.post_id == NewsPost.id).exists())
        elif artist_id is not None:
            artist_target = db.query(NewsTarget).filter_by(artist_id=artist_id).filter(NewsTarget.post_id == NewsPost.id).exists()
            posts = posts.filter((NewsPost.owner_id == artist_id) | artist_target)
        links = []
        for post in posts.order_by(NewsPost.id.desc()):
            edit = e(manage_url(artist_id=artist_id, post_id=post.id))
            state = "Veröffentlicht" if post.published else "Entwurf"
            links.append(f'<li><a class="btn btn-secondary" href="{edit}">{e(post.title)}</a> · {state}</li>')
        new_post = e(manage_url(artist_id=artist_id, create=1))
        site = db.get(ArtistWebsite, artist_id) if artist_id is not None else None
        public_url = f"/@{site.slug}/news" if site and site.published else ("/news" if artist_id is None else "")
        public_link = f' <a class="btn btn-secondary" href="{public_url}">Öffentliche News</a>' if public_url else ""
        body = f'<p><a class="btn" href="{new_post}">Website-News schreiben</a>{public_link}</p>'
        if user.role == "admin":
            body += f'<p><a href="{MANAGE}">Alle Website-Beiträge</a></p>' + account_settings(db)
        return news_workspace(db, user, artist_id, "Website-News", body + f'<ul>{"".join(links)}</ul>', notice)

    @app.post(MANAGE)
    def save_news(artist_id: int | None = None, post_id: int | None = None,
                  title: str = Form(..., max_length=160), slug: str = Form("", max_length=80),
                  excerpt: str = Form("", max_length=320), body: str = Form("", max_length=CONTENT_LIMIT),
                  seo_title: str = Form("", max_length=160), seo_description: str = Form("", max_length=500),
                  canonical_url: str = Form("", max_length=2048), image_alt: str = Form("", max_length=240),
                  published: bool = Form(False), central: bool = Form(False), internal: bool = Form(False), targets: list[int] = Form([]),
                  front_pages: list[str] = Form([]), audiences: list[str] = Form([]), priority: bool = Form(False), show_on_home: bool = Form(False),
                  cover: UploadFile | None = File(None), remove_image: bool = Form(False), cloud_cover_id: int | None = Form(None),
                  db=Depends(get_db), user=Depends(account)):
        require_context(db, user, artist_id)
        post = editable_post(db, user, artist_id, post_id, lock=True)[0] if post_id is not None else None
        existing_image = bool(post and post.has_image)
        target_ids = set(targets) if user.role == "admin" else {artist_id}
        front_pages = set(front_pages) if user.role == "admin" else set()
        audiences = set(audiences) if user.role == "admin" else set()
        valid_audiences = {"all", "role:admin", "role:user", "role:edit"}
        group_table = base.metadata.tables["permission_groups"]
        valid_audiences.update(f"group:{row.id}" for row in db.execute(group_table.select()).all())
        if front_pages - {"agency", "record"} or audiences - valid_audiences:
            raise HTTPException(422, "Ungültige News-Zielgruppe.")
        central = ("agency" in front_pages) if user.role == "admin" else False
        internal = bool(audiences) if user.role == "admin" else False
        priority = priority and user.role == "admin"
        show_on_home = show_on_home and user.role == "admin"
        title, slug, body, canonical_url = title.strip(), slug.strip().lower(), formatted_html(body), canonical_url.strip()
        values = dict(title=title, slug=slug, excerpt=excerpt.strip(), body=body, seo_title=seo_title.strip(),
                      seo_description=seo_description.strip(), canonical_url=canonical_url, image_alt=image_alt.strip(),
                      published=published, central=central, priority=priority, show_on_home=show_on_home)

        def invalid(message):
            form_values = SimpleNamespace(**values, internal=internal, has_image=existing_image)
            return news_form(db, user, artist_id, post_id, form_values, target_ids, message)

        if not title or len(body) > CONTENT_LIMIT or (published and not body):
            return invalid("Bitte einen Titel und zum Veröffentlichen einen gültigen Beitragstext eingeben.")
        if canonical_url and not https_link(canonical_url):
            return invalid("Bitte eine gültige kanonische HTTPS-Adresse eingeben.")
        if published and not (front_pages or internal or target_ids):
            return invalid("Bitte mindestens ein Veröffentlichungsziel auswählen.")
        if target_ids and db.query(Artist).filter(Artist.id.in_(target_ids)).count() != len(target_ids):
            return invalid("Mindestens eine ausgewählte Künstlerseite existiert nicht mehr.")
        if not slug:
            origin = slug_base(title) or "beitrag"
            slug = post.slug if post else origin
            number = 2
            while post is None and db.get(NewsSlug, slug):
                slug = f"{origin}-{number}"
                number += 1
        if not SLUG.fullmatch(slug):
            return invalid("Der Permalink darf Buchstaben a–z, Zahlen, Bindestriche und Unterstriche enthalten.")
        reservation = db.get(NewsSlug, slug)
        if reservation and (post is None or reservation.post_id != post.id):
            return invalid("Dieser Permalink ist bereits vergeben.")
        image = None
        cloud_item = None
        if cloud_cover_id is not None and not remove_image:
            table = base.metadata.tables["cloud_items"]
            cloud_item = db.execute(table.select().where(table.c.id == cloud_cover_id)).first()
            if not cloud_item or cloud_item.is_folder or not user_has_cloud_access(cloud_item, user):
                return invalid("Das ausgewählte Mediathek-Bild ist nicht zugänglich.")
            suffix = os.path.splitext(cloud_item.name)[1].lower()
            if suffix not in {".jpg", ".jpeg", ".png", ".webp"}:
                return invalid("Bitte ein JPG-, PNG- oder WebP-Bild auswählen.")
            path = os.path.join(CLOUD_DIR, f"{cloud_item.id}_{cloud_item.name}")
            if not os.path.isfile(path):
                return invalid("Das ausgewählte Mediathek-Bild wurde nicht gefunden.")
            try:
                with open(path, "rb") as source:
                    prepare_image(UploadFile(file=source, filename=cloud_item.name))
            except (HTTPException, OSError):
                return invalid("Das ausgewählte Mediathek-Bild ist ungültig oder zu groß.")
        if cover and cover.filename:
            try:
                image = prepare_image(cover)
            except HTTPException as exc:
                return invalid(str(exc.detail).replace("Profilbilder und Logos", "Beitragsbilder"))
        post = post or NewsPost(owner_id=artist_id)
        for key, value in values.items():
            setattr(post, key, value)
        post.slug = slug
        if published and post.published_at is None:
            post.published_at = datetime.now(timezone.utc)
        if image is not None or remove_image:
            post.image = image
            post.has_image = image is not None
        db.add(post)
        try:
            db.flush()
            linked_image = db.get(NewsCloudImage, post.id)
            if remove_image or image is not None or cloud_item:
                if linked_image:
                    db.delete(linked_image)
                    db.flush()
                if cloud_item and image is None and not remove_image:
                    db.add(NewsCloudImage(post_id=post.id, item_id=cloud_item.id))
                    post.image = None
                    post.has_image = True
            entry = db.get(InternalNews, post.id)
            if user.role == "admin":
                if internal and not entry:
                    db.add(InternalNews(post_id=post.id))
                elif not internal and entry:
                    db.delete(entry)
            if reservation is None:
                db.add(NewsSlug(slug=slug, post_id=post.id))
            current = {target.artist_id: target for target in db.query(NewsTarget).filter_by(post_id=post.id)}
            for artist in current.keys() - target_ids:
                db.delete(current[artist])
            for artist in target_ids - current.keys():
                db.add(NewsTarget(post_id=post.id, artist_id=artist))
            current_front_pages = {entry.page: entry for entry in db.query(NewsFrontPage).filter_by(post_id=post.id)}
            for page in current_front_pages.keys() - front_pages:
                db.delete(current_front_pages[page])
            for page in front_pages - current_front_pages.keys():
                db.add(NewsFrontPage(post_id=post.id, page=page))
            current_audiences = {entry.audience: entry for entry in db.query(NewsAudience).filter_by(post_id=post.id)}
            for audience in current_audiences.keys() - audiences:
                db.delete(current_audiences[audience])
            for audience in audiences - current_audiences.keys():
                db.add(NewsAudience(post_id=post.id, audience=audience))
            db.commit()
        except IntegrityError:
            db.rollback()
            return invalid("Der Beitrag konnte nicht gespeichert werden. Bitte den Permalink prüfen und erneut speichern.")
        return RedirectResponse(manage_url(artist_id=artist_id, post_id=post.id, notice="Beitrag gespeichert."), status_code=303)

    @app.get("/agency/internal-news")
    def internal_news(db=Depends(get_db), user=Depends(account)):
        membership = base.metadata.tables["permission_group_members"]
        group_ids = {row.group_id for row in db.execute(membership.select().where(membership.c.user_id == user.id)).all()}
        audiences = {"all", f"role:{user.role}"} | {f"group:{group_id}" for group_id in group_ids}
        posts = (db.query(NewsPost).join(InternalNews, InternalNews.post_id == NewsPost.id)
                 .join(NewsAudience, NewsAudience.post_id == NewsPost.id)
                 .filter(NewsPost.published.is_(True), NewsAudience.audience.in_(audiences))
                 .distinct().order_by(NewsPost.priority.desc(), NewsPost.published_at.desc(), NewsPost.id.desc()).all())
        cards = []
        for post in posts:
            cards.append(f'<article class="card"><h2>{e(post.title)}</h2><div class="rich-text">{formatted_html(post.body)}</div></article>')
        body = '<p><a href="/agency/website-news">News verwalten</a></p>' if user.role == "admin" else ''
        body += ''.join(cards) or '<p>Es sind noch keine internen News vorhanden.</p>'
        return portal_page(db, user, "internal-news", "News", body, "")

    def visible_posts(db, artist, front_page=""):
        query = db.query(NewsPost).filter(NewsPost.published.is_(True))
        if artist is None:
            if front_page:
                placement = db.query(NewsFrontPage).filter_by(post_id=NewsPost.id, page=front_page).exists()
                return query.filter(placement)
            return query.filter(NewsPost.central.is_(True))
        return query.join(NewsTarget, NewsTarget.post_id == NewsPost.id).filter(NewsTarget.artist_id == artist.id)

    def listing(db, artist, root, page_number, front_page="", heading="News"):
        url = f"{root}/news"
        posts = (visible_posts(db, artist, front_page).order_by(NewsPost.priority.desc(), NewsPost.published_at.desc(), NewsPost.id.desc())
                 .offset((page_number - 1) * PAGE_SIZE).limit(PAGE_SIZE + 1).all())
        cards = []
        for post in posts[:PAGE_SIZE]:
            href = f"{url}/{post.slug}"
            cover = (f'<img src="{href}/bild" alt="{e(post.image_alt)}" loading="lazy">' if post.has_image else "")
            excerpt = post.excerpt or excerpt_for(post.body)
            cards.append(f'<article class="news-card">{cover}<div><h2><a href="{href}">{e(post.title)}</a></h2>'
                         f'<p>{e(excerpt)}</p></div></article>')
        page_path = url if page_number == 1 else f"{url}?seite={page_number}"
        newer = f'<a href="{url}?seite={page_number - 1}">Neuere Beiträge</a>' if page_number > 1 else ""
        older = f'<a href="{url}?seite={page_number + 1}">Ältere Beiträge</a>' if len(posts) > PAGE_SIZE else ""
        pages = f'<p>{newer} {older}</p>' if newer or older else ""
        grid = f'<div class="news-grid">{"".join(cards)}</div>' if cards else '<p>Es sind noch keine Beiträge vorhanden.</p>'
        return render_public(db, artist, root, f'<section class="subpage"><h1>{e(heading)}</h1>{grid}{pages}</section>',
                             page="news", path=page_path)

    def article(db, artist, root, slug, *, image=False, normalize_root=False, front_page=""):
        if len(slug) > 80 or not SLUG.fullmatch(slug.lower()):
            raise HTTPException(404)
        post = (visible_posts(db, artist, front_page).join(NewsSlug, NewsSlug.post_id == NewsPost.id)
                .filter(NewsSlug.slug == slug.lower()).first())
        if not post or (image and not post.has_image):
            raise HTTPException(404)
        path = f"{root}/news/{post.slug}"
        if slug != post.slug or normalize_root:
            return RedirectResponse(path + ("/bild" if image else ""), status_code=308,
                                    headers={"Cache-Control": "no-store"})
        if image:
            linked_image = db.get(NewsCloudImage, post.id)
            if linked_image:
                table = base.metadata.tables["cloud_items"]
                item = db.execute(table.select().where(table.c.id == linked_image.item_id)).first()
                if not item or item.is_folder:
                    raise HTTPException(404)
                suffix = os.path.splitext(item.name)[1].lower()
                media_type = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(suffix)
                path = os.path.join(CLOUD_DIR, f"{item.id}_{item.name}")
                if not media_type or not os.path.isfile(path):
                    raise HTTPException(404)
                return FileResponse(path, media_type=media_type, headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})
            return Response(post.image, media_type="image/webp", headers={"Cache-Control": "no-cache",
                                                                          "X-Content-Type-Options": "nosniff"})
        content = (f'<article class="subpage"><p><a href="{root}/news">Alle News</a></p>'
                   f'<h1>{e(post.title)}</h1><div class="rich-text">{formatted_html(post.body)}</div></article>')
        canonical_path = f"/news/{post.slug}" if post.central else path
        return render_public(db, artist, root, content, page="news", path=canonical_path,
                             canonical_url=post.canonical_url, title=post.seo_title or post.title,
                             description=post.seo_description or post.excerpt or excerpt_for(post.body),
                             image=path + "/bild" if post.has_image else "")

    @app.get("/news", response_class=HTMLResponse)
    def agency_news_index(seite: int = Query(1, ge=1, le=100_000), db=Depends(get_db)):
        return listing(db, None, "", seite)

    @app.get("/news/{permalink}", response_class=HTMLResponse)
    def agency_news_article(permalink: str, db=Depends(get_db)):
        return article(db, None, "", permalink)

    @app.get("/news/{permalink}/bild")
    def agency_news_image(permalink: str, db=Depends(get_db)):
        return article(db, None, "", permalink, image=True)

    @app.get("/sal-agency/news", response_class=HTMLResponse)
    def agency_front_news(seite: int = Query(1, ge=1, le=100_000), db=Depends(get_db)):
        return listing(db, None, "/sal-agency", seite, "agency", "SAL Agency · News")

    @app.get("/sal-agency/news/{permalink}", response_class=HTMLResponse)
    def agency_front_article(permalink: str, db=Depends(get_db)):
        return article(db, None, "/sal-agency", permalink, front_page="agency")

    @app.get("/sal-record/news", response_class=HTMLResponse)
    def record_front_news(seite: int = Query(1, ge=1, le=100_000), db=Depends(get_db)):
        return listing(db, None, "/sal-record", seite, "record", "SAL Record · News")

    @app.get("/sal-record/news/{permalink}", response_class=HTMLResponse)
    def record_front_article(permalink: str, db=Depends(get_db)):
        return article(db, None, "/sal-record", permalink, front_page="record")

    @app.get("/@{slug}/news", response_class=HTMLResponse)
    def artist_news_index(slug: str, request: Request, seite: int = Query(1, ge=1, le=100_000), kategorie: str = "", db=Depends(get_db)):
        from modules.artist_website_ext.common import public_root_for_request
        site, artist = published_site(db, slug)
        root = public_root_for_request(request, site.slug, getattr(site, "primary_domain", "") or "")
        try:
            np_row = db.execute(
                text("SELECT enabled FROM agency_newspro_settings WHERE artist_id = :aid LIMIT 1"),
                {"aid": int(artist.id)},
            ).fetchone()
            if np_row and bool(np_row[0]):
                qs = f"?kategorie={urlencode({'k': kategorie})[2:]}" if kategorie else ""
                return RedirectResponse(f"{root}/news/{qs}", status_code=307)
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass
        if slug != site.slug:
            return RedirectResponse(f"{root}/news" + (f"?seite={seite}" if seite > 1 else ""), status_code=308)
        return listing(db, artist, root, seite)

    @app.get("/@{slug}/news/{permalink}", response_class=HTMLResponse)
    def artist_news_article(slug: str, permalink: str, db=Depends(get_db)):
        site, artist = published_site(db, slug)
        return article(db, artist, f"/@{site.slug}", permalink, normalize_root=slug != site.slug)

    @app.get("/@{slug}/news/{permalink}/bild")
    def artist_news_image(slug: str, permalink: str, db=Depends(get_db)):
        site, artist = published_site(db, slug)
        return article(db, artist, f"/@{site.slug}", permalink, image=True, normalize_root=slug != site.slug)

    return news_link, artist_access
