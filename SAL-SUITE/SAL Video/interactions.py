"""Interactions for SAL Videos. All changes are scoped to the signed-in account."""
import json
import secrets
import time
import re
from html import escape
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from watermark import watermark_assets, watermark_markup
from video_metrics import video_metrics

db_factory = None
active_channel_for_request = None
migrate_subscriptions = None
prefix = '/SALVideos'


def redirect(video_id):
    return RedirectResponse(prefix + '/watch/' + video_id + '#comments', status_code=303)


def share_button(url, title):
    return (f'<span class="share-control"><button type="button" class="share-button" '
            f'data-share-url="{escape(url, quote=True)}" data-share-title="{escape(title, quote=True)}">'
            'Teilen</button><span data-share-status role="status" aria-live="polite"></span></span>')


def subscription_button(channel_id, user, selected, back, show_count=True):
    with db_factory() as db:
        if user:
            migrate_subscriptions(db, user, selected)
        count = db.execute('SELECT (SELECT count(*) FROM channel_subscriptions WHERE channel_id=channels.id) + (SELECT count(*) FROM channel_profile_subscriptions WHERE channel_id=channels.id) + subscriber_boost FROM channels WHERE id=?', (channel_id,)).fetchone()[0]
        if selected:
            subscribed = db.execute('''SELECT 1 FROM channel_profile_subscriptions WHERE channel_id=? AND subscriber_channel_id=?
                                       UNION ALL SELECT 1 FROM channel_subscriptions WHERE channel_id=? AND user_id=? LIMIT 1''',
                                    (channel_id, selected['id'], channel_id, user['id'])).fetchone()
        else:
            subscribed = user and db.execute('SELECT 1 FROM channel_subscriptions WHERE channel_id=? AND user_id=?', (channel_id, user['id'])).fetchone()
    label = 'Abonniert · Abo beenden' if subscribed else 'Abonnieren'
    count_text = f' <small>{count} Abos</small>' if show_count else ''
    if not user:
        return f' <a class="button subscription-button" href="{prefix}/login">Abonnieren</a>{count_text}'
    state = ' subscribed' if subscribed else ''
    return f''' <form class="subscription-form" method="post" action="{prefix}/channels/{channel_id}/subscribe"><input type="hidden" name="back" value="{escape(back, quote=True)}"><button class="subscription-button{state}" type="submit">{label}</button></form>{count_text}'''

def comment_vote(kind, item, positive, negative, user, selected=0):
    if not user:
        return f'<a class="button" href="{prefix}/login">👍 {positive} · 👎 {negative}</a>'
    return ''.join(
        f'<form class="async-vote" method="post" action="{prefix}/interactions/{kind}/{item}/vote">'
        f'<button name="value" value="{value}" aria-pressed="{str(selected == value).lower()}">{icon} <span>{count}</span></button></form> '
        for value, icon, count in [(1, '👍', positive), (-1, '👎', negative)]
    )


def render_comment(c, user, children=None, depth=0, video_channel_id=None, request=None):
    children = children or {}
    name = c['channel_title'] or c['username']
    from modules.account_security import render_badge_html, resolve_user_display_badge
    with db_factory() as db:
        chosen_badge = resolve_user_display_badge(db, int(c['user_id']), context_channel_id=video_channel_id, author_channel_id=c['channel_id'])
    badges = render_badge_html(chosen_badge, compact=True)
    avatar = f'<img src="{prefix}/channels/{c["channel_id"]}/avatar" alt="" class="comment-avatar">' if c['channel_avatar'] else f'<span class="comment-avatar comment-avatar-placeholder">{escape(name[:1].upper())}</span>'
    reply = f'<details><summary>Antworten</summary><form class="async-comment" method="post" action="{prefix}/watch/{c["video_id"]}/comments"><input type="hidden" name="parent_id" value="{c["id"]}"><textarea name="body" maxlength="3000" required aria-label="Antwort"></textarea><button>Antwort senden</button></form></details>' if user else ''
    report = f'<details class="comment-report"><summary>Melden</summary><form method="post" action="{prefix}/watch/{c["video_id"]}/report"><input type="hidden" name="comment_id" value="{c["id"]}"><label>Grund<textarea name="reason" maxlength="1000" required></textarea></label><button>Meldung senden</button></form></details>' if user else ''
    nested = ''.join(render_comment(child, user, children, depth + 1, video_channel_id=video_channel_id, request=request) for child in children.get(c['id'], [])) if depth < 50 else ''
    from modules.site_formatting import format_date_value, get_configured_date_format
    comment_date_txt = format_date_value(c['created_at'], get_configured_date_format(db_factory), include_time=True)
    actions = attributes = ""
    if user and request is not None and "sal_comment_manage" not in getattr(request.state, "disabled_video_modules", ()):
        from modules.features.sal_comment_manage import _is_admin
        if int(c["user_id"]) == int(user["id"]) or _is_admin(request, user):
            attributes = f' data-cm-video="{escape(c["video_id"], quote=True)}" data-cm-body="{escape(c["body"], quote=True)}"'
            actions = ('<span class="sal-cm-actions"><button type="button" class="sal-cm-btn" data-cm-action="edit">Bearbeiten</button>'
                       '<button type="button" class="sal-cm-btn is-del" data-cm-action="delete">Löschen</button></span>')
    return f'''<article class="watch-comment" id="comment-{c["id"]}"{attributes}><div class="comment-head">{avatar}<strong>{escape(name)}</strong>{badges}<small>{escape(comment_date_txt)}</small></div><div class="comment-body"><p>{escape(c["body"])}</p><div class="vote-group">{comment_vote("comment", c["id"], c["likes"], c["dislikes"], user, c["my_vote"])} {report} {reply} {actions}</div><div class="comment-replies">{nested}</div></div></article>'''


def _render_watch_playlist_panel(db, request, user, video_id: str, forced_playlist_id: int | None = None) -> str:
    if forced_playlist_id is not None:
        playlist_id = int(forced_playlist_id)
    else:
        raw_list = (request.query_params.get('list') or '').strip()
        if not raw_list or not re.fullmatch(r'[0-9]{1,10}', raw_list):
            return ''
        playlist_id = int(raw_list)
    token = (request.query_params.get('token') or '').strip()
    loop_on = request.query_params.get('loop') == '1'
    shuffle_on = request.query_params.get('shuffle') == '1'

    playlist = db.execute(
        'SELECT p.*, c.title AS channel_title, c.name AS channel_name, c.user_id AS owner_user_id, c.channel_visibility '
        'FROM playlists p JOIN channels c ON c.id=p.channel_id WHERE p.id=?',
        (playlist_id,),
    ).fetchone()
    if not playlist or (playlist['channel_visibility'] == 'private' and (not user or user['id'] != playlist['owner_user_id'])):
        return ''

    is_owner_or_admin = bool(
        user and (
            user['is_admin']
            or user['id'] == playlist['owner_user_id']
            or db.execute(
                'SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',
                (playlist['channel_id'], user['id']),
            ).fetchone()
        )
    )
    has_home_section = False
    try:
        has_home_section = bool(
            db.execute(
                "SELECT 1 FROM channel_home_sections WHERE kind='playlist' AND playlist_id=?",
                (playlist_id,),
            ).fetchone()
        )
    except Exception:
        has_home_section = False
    valid_token = bool(token and playlist['share_token'] and secrets.compare_digest(token, playlist['share_token']))
    if not (playlist['show_on_home'] or has_home_section or valid_token or is_owner_or_admin):
        return ''

    visibility_clause = "" if is_owner_or_admin else "AND v.visibility='public'"
    items = db.execute(
        f'''SELECT v.id, v.title, v.thumbnail, c.title AS channel_title
            FROM playlist_videos pv
            JOIN videos v ON v.id=pv.video_id
            JOIN channels c ON c.id=v.channel_id
            WHERE pv.playlist_id=? AND (c.channel_visibility<>'private' OR c.user_id=?) {visibility_clause}
            ORDER BY pv.position''',
        (playlist_id, user['id'] if user else 0),
    ).fetchall()
    if not items:
        return ''

    from modules.playlists import get_playlist_public_code
    pl_code = get_playlist_public_code(db, playlist_id)

    def item_url(vid: str) -> str:
        params = {}
        if vid != items[0]['id']:
            params['v'] = vid
        if valid_token:
            params['token'] = token
        if loop_on:
            params['loop'] = '1'
        if shuffle_on:
            params['shuffle'] = '1'
        qs = ('?' + urlencode(params)) if params else ''
        return f'{prefix}/playlist/{quote(pl_code)}{qs}'

    current_idx = next((i for i, it in enumerate(items) if it['id'] == video_id), 0)
    prev_id = items[current_idx - 1]['id'] if current_idx > 0 else (items[-1]['id'] if loop_on and len(items) > 1 else '')
    next_id = items[current_idx + 1]['id'] if current_idx + 1 < len(items) else (items[0]['id'] if loop_on and len(items) > 1 else '')
    overview_url = (
        f'{prefix}/shared-playlists/{quote(token)}'
        if valid_token
        else f'{prefix}/playlists/public/{playlist_id}'
    )

    rows = []
    for idx, it in enumerate(items, 1):
        is_active = it['id'] == video_id
        thumb = (
            f'<img src="{prefix}/api/videos/{quote(it["id"])}/thumbnail" alt="" loading="lazy">'
            if it['thumbnail']
            else '<span class="pl-panel-thumb-ph">▶</span>'
        )
        aria_cur = ' aria-current="true"' if is_active else ''
        rows.append(
            f'<a class="pl-panel-item{" active" if is_active else ""}" href="{item_url(it["id"])}" '
            f'data-playlist-item="{quote(it["id"])}" data-playlist-index="{idx}"{aria_cur}>'
            f'<span class="pl-panel-idx">{"▶" if is_active else idx}</span>'
            f'<span class="pl-panel-thumb">{thumb}</span>'
            f'<span class="pl-panel-meta"><strong>{escape(it["title"])}</strong>'
            f'<small>{escape(it["channel_title"])}</small></span></a>'
        )

    return f'''<section class="watch-playlist-panel" id="watch-playlist"
        data-playlist-id="{playlist_id}"
        data-playlist-code="{quote(pl_code)}"
        data-playlist-url="{prefix}/playlist/{quote(pl_code)}"
        data-api-base="{prefix}/api/playlists/{quote(pl_code)}/video"
        data-playlist-token="{escape(token if valid_token else '', quote=True)}"
        data-current-video="{quote(video_id)}"
        data-loop="{"1" if loop_on else "0"}"
        data-shuffle="{"1" if shuffle_on else "0"}"
        aria-label="Aktive Playlist">
        <div class="pl-panel-header">
            <div class="pl-panel-head-top">
                <div class="pl-panel-titles">
                    <a class="pl-panel-title" href="{overview_url}">{escape(playlist["title"])}</a>
                    <div class="pl-panel-sub" id="pl-panel-counter">{escape(playlist["channel_title"])} · {current_idx + 1}/{len(items)}</div>
                </div>
                <a class="pl-panel-close" href="{prefix}/watch/{quote(video_id)}" title="Playlist schließen" aria-label="Playlist schließen">✕</a>
            </div>
            <div class="pl-panel-controls">
                <button type="button" id="pl-toggle-loop" aria-pressed="{"true" if loop_on else "false"}" title="Playlist wiederholen">🔁</button>
                <button type="button" id="pl-toggle-shuffle" aria-pressed="{"true" if shuffle_on else "false"}" title="Zufallswiedergabe">🔀</button>
                <span class="pl-panel-spacer"></span>
                <button type="button" id="pl-prev" data-video-id="{quote(prev_id)}" {"disabled" if not prev_id else ""} title="Vorheriges Video">⏮</button>
                <button type="button" id="pl-next" data-video-id="{quote(next_id)}" {"disabled" if not next_id else ""} title="Nächstes Video">⏭</button>
            </div>
        </div>
        <div class="pl-panel-list" id="watch-playlist-list">{"".join(rows)}</div>
    </section>'''


def _render_watch_podcast_panel(db, request, user, video_id: str, forced_podcast_id: int | None = None) -> str:
    if forced_podcast_id is not None:
        podcast_id = int(forced_podcast_id)
    else:
        raw_pod = (request.query_params.get('podcast') or '').strip()
        if not raw_pod or not re.fullmatch(r'[0-9]{1,10}', raw_pod):
            return ''
        podcast_id = int(raw_pod)
    loop_on = request.query_params.get('loop') == '1'
    shuffle_on = request.query_params.get('shuffle') == '1'

    podcast = db.execute(
        'SELECT p.*, c.title AS channel_title, c.name AS channel_name, c.user_id AS owner_user_id, c.channel_visibility '
        'FROM podcasts p JOIN channels c ON c.id=p.channel_id WHERE p.id=?',
        (podcast_id,),
    ).fetchone()
    if not podcast or (podcast['channel_visibility'] == 'private' and (not user or user['id'] != podcast['owner_user_id'])):
        return ''

    is_owner_or_admin = bool(
        user and (
            user['is_admin']
            or user['id'] == podcast['owner_user_id']
            or db.execute(
                'SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',
                (podcast['channel_id'], user['id']),
            ).fetchone()
        )
    )
    if podcast['visibility'] != 'public' and not is_owner_or_admin:
        return ''

    visibility_clause = "" if is_owner_or_admin else "AND v.visibility='public'"
    items = db.execute(
        f'''SELECT v.id, v.title, v.thumbnail, c.title AS channel_title
            FROM podcast_episodes pe
            JOIN videos v ON v.id=pe.video_id
            JOIN channels c ON c.id=v.channel_id
            WHERE pe.podcast_id=? AND (c.channel_visibility<>'private' OR c.user_id=?) {visibility_clause}
            ORDER BY pe.position, pe.video_id''',
        (podcast_id, user['id'] if user else 0),
    ).fetchall()
    if not items:
        return ''

    def item_url(vid: str) -> str:
        params = {}
        if vid != items[0]['id']:
            params['v'] = vid
        if loop_on:
            params['loop'] = '1'
        if shuffle_on:
            params['shuffle'] = '1'
        qs = ('?' + urlencode(params)) if params else ''
        return f'{prefix}/podcasts/{podcast_id}/play{qs}'

    current_idx = next((i for i, it in enumerate(items) if it['id'] == video_id), 0)
    prev_id = items[current_idx - 1]['id'] if current_idx > 0 else (items[-1]['id'] if loop_on and len(items) > 1 else '')
    next_id = items[current_idx + 1]['id'] if current_idx + 1 < len(items) else (items[0]['id'] if loop_on and len(items) > 1 else '')
    overview_url = f'{prefix}/podcasts/{podcast_id}'

    rows = []
    for idx, it in enumerate(items, 1):
        is_active = it['id'] == video_id
        if it['thumbnail']:
            thumb = f'<img src="{prefix}/api/videos/{quote(it["id"])}/thumbnail" alt="" loading="lazy">'
        elif podcast['cover']:
            thumb = f'<img src="{prefix}/podcasts/{podcast_id}/cover" alt="" loading="lazy">'
        else:
            thumb = '<span class="pl-panel-thumb-ph">🎙️</span>'
        aria_cur = ' aria-current="true"' if is_active else ''
        rows.append(
            f'<a class="pl-panel-item{" active" if is_active else ""}" href="{item_url(it["id"])}" '
            f'data-playlist-item="{quote(it["id"])}" data-playlist-index="{idx}"{aria_cur}>'
            f'<span class="pl-panel-idx">{"▶" if is_active else idx}</span>'
            f'<span class="pl-panel-thumb">{thumb}</span>'
            f'<span class="pl-panel-meta"><strong>{escape(it["title"])}</strong>'
            f'<small>{escape(it["channel_title"])}</small></span></a>'
        )

    return f'''<section class="watch-playlist-panel" id="watch-playlist"
        data-playlist-id="{podcast_id}"
        data-playlist-code="{podcast_id}"
        data-playlist-kind="podcast"
        data-playlist-url="{prefix}/podcasts/{podcast_id}/play"
        data-api-base="{prefix}/api/podcasts/{podcast_id}/video"
        data-playlist-token=""
        data-current-video="{quote(video_id)}"
        data-loop="{"1" if loop_on else "0"}"
        data-shuffle="{"1" if shuffle_on else "0"}"
        aria-label="Aktiver Podcast">
        <div class="pl-panel-header">
            <div class="pl-panel-head-top">
                <div class="pl-panel-titles">
                    <a class="pl-panel-title" href="{overview_url}">🎙️ {escape(podcast["title"])}</a>
                    <div class="pl-panel-sub" id="pl-panel-counter">{escape(podcast["channel_title"])} · {current_idx + 1}/{len(items)}</div>
                </div>
                <a class="pl-panel-close" href="{prefix}/watch/{quote(video_id)}" title="Podcast-Liste schließen" aria-label="Podcast-Liste schließen">✕</a>
            </div>
            <div class="pl-panel-controls">
                <button type="button" id="pl-toggle-loop" aria-pressed="{"true" if loop_on else "false"}" title="Podcast wiederholen">🔁</button>
                <button type="button" id="pl-toggle-shuffle" aria-pressed="{"true" if shuffle_on else "false"}" title="Zufallswiedergabe">🔀</button>
                <span class="pl-panel-spacer"></span>
                <button type="button" id="pl-prev" data-video-id="{quote(prev_id)}" {"disabled" if not prev_id else ""} title="Vorherige Folge">⏮</button>
                <button type="button" id="pl-next" data-video-id="{quote(next_id)}" {"disabled" if not next_id else ""} title="Nächste Folge">⏭</button>
            </div>
        </div>
        <div class="pl-panel-list" id="watch-playlist-list">{"".join(rows)}</div>
    </section>'''


def render_watch(video, user, request, can_edit, forced_playlist_id: int | None = None, forced_podcast_id: int | None = None):
    video_id = video['id']
    viewer = request.session.setdefault('view_token', secrets.token_hex(16))
    from ads import player_ads
    from modules.packages import channel_has_paid_ads_privilege, effective_user_entitlements, ensure_package_tables, user_can_download_video
    with db_factory() as db:
        ensure_package_tables(db)
        channel = db.execute('SELECT * FROM channels WHERE id=?', (video['channel_id'],)).fetchone()
        ent = effective_user_entitlements(db, user['id'] if user else None)
        can_offline_download = user_can_download_video(db, user['id'] if user else None, int(video['channel_id']))
        video_ads_on = bool(video['paid_ads_enabled']) if 'paid_ads_enabled' in video.keys() else True
        ch_paid_ok = bool(channel and channel_has_paid_ads_privilege(db, channel) and channel['monetize_ads_active'] and video_ads_on)
        ads = player_ads(
            db,
            prefix,
            user_is_premium=not ent['show_regular_ads'],
            channel_paid_ads_allowed=ch_paid_ok,
            video_id=video_id,
            channel_id=int(video['channel_id']),
            show_regular_ads=ent['show_regular_ads'],
            show_premium_ads=ent['show_premium_ads'],
        )
        db.execute("INSERT OR IGNORE INTO video_views(video_id,viewer,day) VALUES (?,?,date('now'))", (video_id, viewer))
        views = db.execute('SELECT (SELECT count(*) FROM video_views WHERE video_id=videos.id) + COALESCE(view_boost,0) FROM videos WHERE id=?', (video_id,)).fetchone()[0]
        reactions = dict(db.execute('SELECT value,count(*) FROM video_reactions WHERE video_id=? GROUP BY value', (video_id,)).fetchall())
        comments = db.execute('''SELECT c.*,u.username,ch.name AS channel_name,ch.title AS channel_title,ch.avatar AS channel_avatar,
            (SELECT count(*) FROM comment_reactions r WHERE r.comment_id=c.id AND r.value=1) AS likes,
            (SELECT count(*) FROM comment_reactions r WHERE r.comment_id=c.id AND r.value=-1) AS dislikes,
            COALESCE((SELECT value FROM comment_reactions r WHERE r.comment_id=c.id AND r.user_id=?),0) AS my_vote
            FROM video_comments c JOIN users u ON u.id=c.user_id LEFT JOIN channels ch ON ch.id=c.channel_id
            WHERE c.video_id=? ORDER BY c.id''', (user['id'] if user else None, video_id)).fetchall()
        my_vote = db.execute('SELECT value FROM video_reactions WHERE video_id=? AND user_id=?', (video_id, user['id'])).fetchone() if user else None
        recommendations = db.execute('''SELECT v.id,v.title,v.thumbnail,v.channel_id,c.title AS channel_title,
            (SELECT count(*) FROM video_views vv WHERE vv.video_id=v.id) + COALESCE(v.view_boost,0) AS view_count,
            (SELECT count(*) FROM video_reactions r WHERE r.video_id=v.id AND r.value=1) + COALESCE(v.like_boost,0) AS like_count,
            (SELECT count(*) FROM video_reactions r WHERE r.video_id=v.id AND r.value=-1) AS dislike_count,
            (SELECT count(*) FROM video_comments cmt WHERE cmt.video_id=v.id) AS comment_count
            FROM videos v JOIN channels c ON c.id=v.channel_id
            WHERE c.channel_visibility='public' AND v.visibility='public' AND v.is_short=0 AND v.id<>?
            ORDER BY CASE WHEN v.channel_id=? THEN 0 ELSE 1 END, v.created_at DESC,v.id DESC LIMIT 12''',
            (video_id, video['channel_id'])).fetchall()
        playlist_panel = _render_watch_playlist_panel(db, request, user, video_id, forced_playlist_id=forced_playlist_id)
        if not playlist_panel:
            playlist_panel = _render_watch_podcast_panel(db, request, user, video_id, forced_podcast_id=forced_podcast_id)
    def vote(kind, item, positive, negative):
        return comment_vote(kind, item, positive, negative, user, my_vote['value'] if my_vote else 0)
    def report(comment_id=None):
        if not user:
            return ''
        extra = f'<input type="hidden" name="comment_id" value="{comment_id}">' if comment_id else ''
        return f'<details style="display:inline-block"><summary>Melden</summary><form method="post" action="{prefix}/watch/{video_id}/report">{extra}<label>Grund<textarea name="reason" maxlength="1000" required></textarea></label><button>Meldung senden</button></form></details>'
    children = {}
    for c in comments:
        children.setdefault(c['parent_id'], []).append(c)
    entries = ''.join(render_comment(c, user, children, video_channel_id=video['channel_id'], request=request) for c in reversed(children.get(None, [])))
    form = f'<form class="async-comment" method="post" action="{prefix}/watch/{video_id}/comments"><label>Dein Kommentar<textarea name="body" maxlength="3000" required></textarea></label><button>Kommentieren</button></form>' if user else f'<p><a href="{prefix}/login">Melde dich an, um zu kommentieren.</a></p>'
    avatar = f'<img src="{prefix}/channels/{video["channel_id"]}/avatar" alt="" style="width:48px;height:48px;border-radius:50%;object-fit:cover;vertical-align:middle">' if channel and channel['avatar'] else ''
    edit = f'<button type="button" class="edit-video" data-id="{video_id}">Video bearbeiten</button>' if can_edit else ''
    selected = active_channel_for_request(request, user) if user else None
    subscribe = subscription_button(video['channel_id'], user, selected, prefix + '/watch/' + video_id) if not selected or selected['id'] != video['channel_id'] else '<span class="subscription-owner">Dein Kanal</span>'
    donate_url = (channel['paypal_donate_url'] if channel and 'paypal_donate_url' in channel.keys() else '') or ''
    donate_lbl = (channel['paypal_donate_label'] if channel and 'paypal_donate_label' in channel.keys() else '') or ''
    donate_btn = (
        f'<a class="button paypal-donate-btn" href="{escape(donate_url, quote=True)}" target="_blank" rel="noopener noreferrer" '
        f'style="display:inline-flex;align-items:center;gap:6px;background:linear-gradient(135deg,#0070ba,#003087)!important;'
        f'color:#fff!important;border:1px solid #38bdf8!important;border-radius:999px!important;padding:8px 13px!important;'
        f'font-size:13px!important;font-weight:700!important;text-decoration:none!important;white-space:nowrap">'
        f'💙 {escape(donate_lbl.strip()[:40] or "PayPal Spenden")}</a>'
        if donate_url.startswith('https://') else ''
    )
    share = share_button(prefix + '/watch/' + video_id, video['title']) if video['visibility'] == 'public' else ''
    thumb_url_attr = f'{prefix}/api/videos/{video_id}/thumbnail' if video['thumbnail'] else ''
    if can_offline_download:
        offline_btn = (
            f'<button type="button" data-offline-save '
            f'data-video-id="{escape(video_id, quote=True)}" '
            f'data-video-title="{escape(video["title"], quote=True)}" '
            f'data-video-channel="{escape(video["channel_title"], quote=True)}" '
            f'data-media-url="{prefix}/media/{escape(video_id, quote=True)}" '
            f'data-thumb-url="{escape(thumb_url_attr, quote=True)}" '
            f'aria-pressed="false">⬇ Offline speichern</button>'
        )
    else:
        offline_btn = f'<a class="button" href="{prefix}/memberships" title="Ab Premium oder Kanal-Mitgliedschaft">🔒 Offline (ab Premium)</a>'
    embed = (f'<details class="embed-control" data-embed-id="{video_id}"><summary>Einbetten</summary><p>Code kopieren und auf deiner Website einf&#252;gen:</p><label>iFrame-Code<textarea data-embed-iframe readonly rows="4" aria-label="iFrame-Einbettungscode"></textarea></label><button type="button" data-embed-copy="iframe">iFrame-Code kopieren</button><label>HTML-Video-Code<textarea data-embed-html readonly rows="4" aria-label="HTML-Video-Einbettungscode"></textarea></label><button type="button" data-embed-copy="html">HTML-Code kopieren</button><p data-embed-status role="status" aria-live="polite"></p></details>' if video['visibility'] == 'public' else '')
    before_url = ads['before']['url'] if ads['before'] else ''
    after_url = ads['after']['url'] if ads['after'] else ''
    before_click = escape(ads['before']['click_url'], quote=True) if ads['before'] else ''
    after_click = escape(ads['after']['click_url'], quote=True) if ads['after'] else ''
    ad_label = escape(ads['before']['title']) if ads['before'] else ''
    after_label = escape(ads['after']['title'], quote=True) if ads['after'] else ''
    before_src = f' src="{before_url}"' if before_url else ''
    ad_plan_json = json.dumps({
        'before_clips': ads.get('before_clips') or [],
        'after_clips': ads.get('after_clips') or [],
        'during_pool': ads.get('during_pool') or [],
        'midroll': ads.get('midroll') or {'mode': 'off'},
    }, ensure_ascii=False).replace('</', '<\\/')
    poster = f' poster="{prefix}/api/videos/{video_id}/thumbnail"' if video['thumbnail'] else ''
    mark = watermark_markup(channel, prefix, 'main-player')
    from pathlib import Path as _Path
    from modules.video_subtitles import has_subtitles_de
    has_de_subs = has_subtitles_de(_Path('/data/videos'), video_id)
    track_de_markup = f'<track id="player-track-de" kind="subtitles" srclang="de" label="Deutsch" src="{prefix}/api/videos/{video_id}/subtitles/de.vtt">' if has_de_subs else ''
    player = f'''<div class="watch-player" id="watch-player"><div id="advertisement" {'hidden' if not before_url else ''}><strong id="ad-title">Werbung: {ad_label}</strong><video id="ad-player" controls playsinline data-click-url="{before_click}" data-after-click="{after_click}"{before_src} data-after="{escape(after_url, quote=True)}" data-after-title="{after_label}"></video><button type="button" id="ad-skip">Werbung überspringen</button></div><video id="main-player" controls playsinline tabindex="0" preload="metadata"{poster} {'hidden' if before_url else ''} src="{prefix}/media/{video_id}">{track_de_markup}</video>{mark}<div class="player-controls" id="player-controls" hidden><label class="player-progress-label"><span class="sr-only">Position</span><input id="player-progress" type="range" min="0" max="1000" value="0"></label><div class="player-buttons" id="player-buttons"><button type="button" id="player-play" aria-label="Wiedergabe">▶</button><button type="button" id="player-mute" aria-label="Ton ausschalten">🔊</button><input id="player-volume" type="range" min="0" max="1" step="0.05" value="1" aria-label="Lautstärke"><span id="player-time">0:00 / 0:00</span><span class="player-spacer"></span><button type="button" id="player-cc" aria-label="Untertitel Deutsch" aria-pressed="false" {'hidden' if not has_de_subs else ''}>CC DE</button><button type="button" id="player-lyrics-btn" aria-label="Songtext anzeigen" aria-pressed="false" hidden>🎵 Lyrics</button><select id="player-speed" aria-label="Wiedergabegeschwindigkeit"><option value="0.5">0,5×</option><option value="0.75">0,75×</option><option value="1" selected>1×</option><option value="1.25">1,25×</option><option value="1.5">1,5×</option><option value="2">2×</option></select><button type="button" id="player-theater" aria-label="Kinomodus aktivieren" aria-pressed="false">▭</button><button type="button" id="player-fullscreen" aria-label="Vollbild">⛶</button></div></div><script type="application/json" id="watch-ad-plan">{ad_plan_json}</script></div>'''
    lyrics_panel_html = '''<section class="watch-lyrics-panel" id="watch-lyrics-panel" hidden aria-label="Synchroner Songtext"><div class="watch-lyrics-head"><strong>🎵 Songtext (synchron)</strong><button type="button" id="watch-lyrics-close" aria-label="Songtext schließen">✕</button></div><div class="watch-lyrics-list" id="watch-lyrics-list"></div></section>'''
    from modules.site_formatting import format_date_value, get_configured_date_format
    video_date_txt = format_date_value(video['created_at'], get_configured_date_format(db_factory))
    content = f'''{lyrics_panel_html}<h2 class="watch-title" id="watch-title">{escape(video['title'])}</h2><div class="watch-actions"><div class="watch-channel">{avatar}<a id="watch-channel-link" href="{prefix}/@{quote(video['channel_name'])}"><strong>{escape(video['channel_title'])}</strong></a> {subscribe}</div><div class="vote-group" id="watch-vote-group">{vote('video', video_id, reactions.get(1,0) + int(video['like_boost'] or 0), reactions.get(-1,0))} {donate_btn} {offline_btn} {share} {embed} {report()} {edit}</div></div><section class="watch-description" id="watch-description"><strong id="watch-desc-meta">{views} Aufrufe · {escape(video_date_txt)}</strong><div class="watch-desc-body collapsed" id="watch-desc-body"><p id="watch-desc-text">{escape(video['description'])}</p></div><button type="button" class="watch-desc-toggle" id="watch-desc-toggle" aria-expanded="false" hidden>… mehr anzeigen</button></section><section id="comments"><h2>Kommentare (<span id="comment-count">{len(comments)}</span>)</h2>{form}<div id="comment-list">{entries}</div><p id="no-comments" {'hidden' if entries else ''}>Noch keine Kommentare.</p></section><p id="watch-status" role="status" aria-live="polite"></p>'''
    cards = []
    for item in recommendations:
        thumbnail = f'<img src="{prefix}/api/videos/{quote(item["id"])}/thumbnail" alt="" loading="lazy">' if item['thumbnail'] else '<span class="recommended-placeholder">▶</span>'
        cards.append(f'<a data-recommend-channel="{item["channel_id"]}" data-recommend-title="{escape(item["title"], quote=True)}" class="recommended-video" href="{prefix}/watch/{quote(item["id"])}">{thumbnail}<span class="recommended-meta"><strong>{escape(item["title"])}</strong><span class="recommended-channel">{escape(item["channel_title"])}</span>{video_metrics(item)}</span></a>')
    layout_cls = 'watch-layout has-playlist' if playlist_panel else 'watch-layout'
    return f'''<link rel="stylesheet" href="{prefix}/watch.css?v=20261208"><div data-watch-video-id="{video_id}" hidden></div>{watermark_assets(prefix) if mark else ""}<div class="{layout_cls}"><h1 class="watch-page-title">{escape(video["title"])}</h1>{player}<div class="watch-main">{content}</div><section class="watch-recommendations" data-current-channel="{video["channel_id"]}" data-current-title="{escape(video["title"], quote=True)}">{playlist_panel}<div class="watch-recommendation-items"><h2>Weitere Videos</h2><nav class="recommend-filters" aria-label="Videoempfehlungen filtern"><button type="button" data-recommend-filter="all" aria-pressed="true">Alle</button><button type="button" data-recommend-filter="channel" aria-pressed="false">Von {escape(video["channel_title"])}</button><button type="button" data-recommend-filter="similar" aria-pressed="false">Ähnlich</button></nav><p data-recommend-empty hidden>Keine passenden Videos vorhanden.</p>{"".join(cards) or "<p>Noch keine weiteren Videos vorhanden.</p>"}</div></section></div><script src="{prefix}/watch.js" defer></script><script src="{prefix}/offline-cache.js" defer></script>'''


def install_interactions(app, database, current, active_channel, migrate_channel_subscriptions, video_access, page, route_prefix):
    global db_factory, prefix, active_channel_for_request, migrate_subscriptions
    db_factory, prefix = database, route_prefix
    active_channel_for_request, migrate_subscriptions = active_channel, migrate_channel_subscriptions

    def signed_in(request):
        user = current(request)
        if not user:
            raise HTTPException(401, 'Bitte anmelden.')
        return user

    @app.post('/interactions/{kind}/{item}/vote')
    def reaction(kind: str, item: str, request: Request, value: int = Form(...)):
        user = signed_in(request)
        if kind not in {'video', 'comment'} or value not in {-1, 1}:
            raise HTTPException(422)
        with database() as db:
            if kind == 'comment':
                row = db.execute('SELECT video_id FROM video_comments WHERE id=?', (item,)).fetchone()
                if not row:
                    raise HTTPException(404)
                video_id = row['video_id']
                table, column = 'comment_reactions', 'comment_id'
            else:
                video_id, table, column = item, 'video_reactions', 'video_id'
            video_access(video_id, request)
            previous = db.execute(f'SELECT value FROM {table} WHERE {column}=? AND user_id=?', (item, user['id'])).fetchone()
            if previous and previous['value'] == value:
                db.execute(f'DELETE FROM {table} WHERE {column}=? AND user_id=?', (item, user['id']))
                selected = 0
            else:
                db.execute(f'INSERT INTO {table}({column},user_id,value) VALUES (?,?,?) ON CONFLICT({column},user_id) DO UPDATE SET value=excluded.value', (item, user['id'], value))
                selected = value
            counts = dict(db.execute(f'SELECT value,count(*) FROM {table} WHERE {column}=? GROUP BY value', (item,)).fetchall())
            boost = db.execute('SELECT like_boost FROM videos WHERE id=?', (video_id,)).fetchone()[0] if kind == 'video' else 0
        if request.headers.get('accept') == 'application/json':
            return JSONResponse({'likes': counts.get(1, 0) + boost, 'dislikes': counts.get(-1, 0), 'selected': selected})
        return redirect(video_id)

    @app.post('/channels/{channel_id}/subscribe')
    def subscribe(channel_id: int, request: Request, back: str = Form('')):
        user = signed_in(request)
        selected = active_channel(request, user)
        newly_subscribed = False
        base_url = ''
        with database() as db:
            channel = db.execute('SELECT user_id,name,title FROM channels WHERE id=?', (channel_id,)).fetchone()
            if not channel:
                raise HTTPException(404)
            if selected and selected['id'] == channel_id:
                raise HTTPException(422, 'Der aktive Kanal kann sich nicht selbst abonnieren.')
            migrate_channel_subscriptions(db, user, selected)
            table, column, subscriber = ('channel_profile_subscriptions', 'subscriber_channel_id', selected['id']) if selected else ('channel_subscriptions', 'user_id', user['id'])
            old = db.execute(f'SELECT 1 FROM {table} WHERE channel_id=? AND {column}=?', (channel_id, subscriber)).fetchone()
            legacy = selected and db.execute('SELECT 1 FROM channel_subscriptions WHERE channel_id=? AND user_id=?', (channel_id, user['id'])).fetchone()
            if old or legacy:
                db.execute(f'DELETE FROM {table} WHERE channel_id=? AND {column}=?', (channel_id, subscriber))
                if legacy:
                    db.execute('DELETE FROM channel_subscriptions WHERE channel_id=? AND user_id=?', (channel_id, user['id']))
            else:
                db.execute(f'INSERT INTO {table}(channel_id,{column}) VALUES (?,?)', (channel_id, subscriber))
                newly_subscribed = True
                from modules.mail_service import resolve_public_base_url
                base_url = resolve_public_base_url(request, db, prefix)
        if newly_subscribed:
            from modules.mail_service import dispatch_mail_event_async
            dispatch_mail_event_async(
                database,
                'new_subscriber',
                channel_id=int(channel_id),
                exclude_user_id=int(user['id']),
                context={
                    'channel_title': channel['title'],
                    'actor': selected['title'] if selected else user['username'],
                    'action_label': 'abonniert',
                    'rel_url': f'/@{channel["name"]}',
                },
                base_url=base_url,
            )
        channel_url = prefix + '/@' + channel['name']
        allowed = (channel_url,) + tuple(channel_url + '?view=' + view for view in ('overview', 'videos', 'music', 'artists', 'shorts', 'podcasts', 'about', 'posts'))
        if back not in allowed and not (back.startswith(prefix + '/watch/') and '/' not in back[len(prefix + '/watch/'):]):
            back = allowed[0]
        return RedirectResponse(back, status_code=303)

    @app.post('/watch/{video_id}/report')
    def report_content(video_id: str, request: Request, reason: str = Form(...), comment_id: int = Form(0)):
        user = signed_in(request)
        video_access(video_id, request)
        reason = reason.strip()
        if not 1 <= len(reason) <= 1000:
            raise HTTPException(422)
        with database() as db:
            if comment_id and not db.execute('SELECT 1 FROM video_comments WHERE id=? AND video_id=?', (comment_id, video_id)).fetchone():
                raise HTTPException(404)
            db.execute('INSERT INTO content_reports(video_id,comment_id,user_id,reason) VALUES (?,?,?,?)', (video_id, comment_id or None, user['id'], reason))
            db.execute('INSERT INTO notifications(user_id,message) VALUES (?,?)', (user['id'], 'Deine Meldung ist eingegangen und wird geprüft.'))
        return redirect(video_id)

    @app.post('/channels/{channel_id}/report')
    def report_channel(channel_id: int, request: Request, reason: str = Form(...)):
        user = signed_in(request)
        reason = reason.strip()
        if not 1 <= len(reason) <= 1000:
            raise HTTPException(422)
        with database() as db:
            channel = db.execute('SELECT name FROM channels WHERE id=?', (channel_id,)).fetchone()
            if not channel:
                raise HTTPException(404)
            db.execute('INSERT INTO content_reports(video_id,channel_id,user_id,reason) VALUES (?,?,?,?)', ('', channel_id, user['id'], reason))
            db.execute('INSERT INTO notifications(user_id,message) VALUES (?,?)', (user['id'], 'Deine Kanalmeldung ist eingegangen und wird geprüft.'))
        return RedirectResponse(prefix + '/@' + quote(channel['name']), status_code=303)

    @app.get('/moderation')
    def moderation(request: Request, kind: str = 'video'):
        user = signed_in(request)
        if request.session.get('impersonator_id') or (not user['is_admin'] and request.session.get('admin_until', 0) <= time.time()):
            raise HTTPException(403)
        if kind not in {'video', 'comment', 'channel'}:
            raise HTTPException(404)
        with database() as db:
            rows = db.execute('''SELECT r.*,u.username,v.title,c.body,ch.title AS channel_title,ch.name AS channel_name FROM content_reports r JOIN users u ON u.id=r.user_id LEFT JOIN videos v ON v.id=r.video_id LEFT JOIN video_comments c ON c.id=r.comment_id LEFT JOIN channels ch ON ch.id=r.channel_id WHERE (?='channel' AND r.channel_id IS NOT NULL) OR (?='comment' AND r.comment_id IS NOT NULL AND r.channel_id IS NULL) OR (?='video' AND r.comment_id IS NULL AND r.channel_id IS NULL) ORDER BY r.id DESC''', (kind, kind, kind)).fetchall()
        tabs = ' '.join(f'<a class="button" href="{prefix}/moderation?kind={key}">{label}</a>' for key, label in [('video','Videos'),('comment','Kommentare'),('channel','Kanäle')])
        items = ''.join(f'''<article class="card"><strong>{escape(r['channel_title'] or r['title'] or 'Nicht mehr vorhanden')} · {escape(r['status'])}</strong><p>Gemeldet von {escape(r['username'])} · {escape(r['created_at'])}</p><p>Grund: {escape(r['reason'])}</p><form method="post" action="{prefix}/moderation/{r['id']}/action"><label>Inhalt / Titel<textarea name="content" maxlength="3000">{escape(r['body'] if kind == 'comment' and r['body'] else (r['channel_title'] if kind == 'channel' else r['title']) or '')}</textarea></label><label>Interne Moderationsnotiz<textarea name="note" maxlength="2000">{escape(r['moderator_note'])}</textarea></label><input type="hidden" name="kind" value="{kind}"><button name="action" value="edit">Bearbeiten</button> <button name="action" value="release">Freigeben</button> <button name="action" value="delete" onclick="return confirm('Inhalt wirklich löschen?')">Löschen</button></form></article>''' for r in rows)
        return page('Moderation CP', tabs + (items or '<p>Keine Meldungen vorhanden.</p>'), user['username'])

    @app.get('/notifications')
    def notifications(request: Request):
        user = signed_in(request)
        with database() as db:
            rows = db.execute('SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 100', (user['id'],)).fetchall()
            db.execute('UPDATE notifications SET is_read=1 WHERE user_id=?', (user['id'],))
        def notification_card(row):
            target = row['target_url'] or ''
            link = f'<p><a class="button" href="{escape(target, quote=True)}">Einladung öffnen</a></p>' if re.fullmatch(re.escape(prefix) + r'/live/guest-invitation/[a-f0-9]{48}', target) else ''
            return f'<div class="card">{escape(row["message"])}{link}<br><small>{escape(row["created_at"])}</small></div>'
        return page('Benachrichtigungen', ''.join(notification_card(row) for row in rows) or '<p>Keine Benachrichtigungen.</p>', user['username'])

    @app.post('/moderation/{report_id}/action')
    def moderation_action(report_id: int, request: Request, kind: str = Form(...), action: str = Form(...), content: str = Form(''), note: str = Form('')):
        user = signed_in(request)
        if request.session.get('impersonator_id') or (not user['is_admin'] and request.session.get('admin_until', 0) <= time.time()):
            raise HTTPException(403)
        if kind not in {'video', 'comment', 'channel'} or action not in {'edit', 'release', 'delete'} or len(note) > 2000 or len(content) > 3000:
            raise HTTPException(422)
        with database() as db:
            report = db.execute('SELECT * FROM content_reports WHERE id=?', (report_id,)).fetchone()
            if not report:
                raise HTTPException(404)
            actual = 'channel' if report['channel_id'] else 'comment' if report['comment_id'] else 'video'
            if actual != kind:
                raise HTTPException(422)
            if kind == 'channel':
                item = db.execute('SELECT user_id FROM channels WHERE id=?', (report['channel_id'],)).fetchone()
                if action == 'delete':
                    raise HTTPException(409, 'Kanäle können hier noch nicht sicher gelöscht werden.')
                if item and action == 'edit':
                    if not 1 <= len(content.strip()) <= 100: raise HTTPException(422)
                    db.execute('UPDATE channels SET title=? WHERE id=?', (content.strip(), report['channel_id']))
            elif kind == 'comment':
                item = db.execute('SELECT user_id FROM video_comments WHERE id=? AND video_id=?', (report['comment_id'], report['video_id'])).fetchone()
                if item and action == 'edit':
                    if not content.strip(): raise HTTPException(422)
                    db.execute('UPDATE video_comments SET body=? WHERE id=?', (content.strip(), report['comment_id']))
                elif item and action == 'delete':
                    db.execute('UPDATE video_comments SET body=? WHERE id=?', ('[Kommentar durch Moderation entfernt]', report['comment_id']))
            else:
                item = db.execute('SELECT channels.user_id,videos.cloud_item_id,videos.filename FROM videos JOIN channels ON channels.id=videos.channel_id WHERE videos.id=?', (report['video_id'],)).fetchone()
                if item and action == 'edit':
                    if not 1 <= len(content.strip()) <= 100: raise HTTPException(422)
                    db.execute('UPDATE videos SET title=? WHERE id=?', (content.strip(), report['video_id']))
                elif item and action == 'delete':
                    if item['cloud_item_id']:
                        raise HTTPException(409, 'Cloud-verknüpfte Videos können noch nicht sicher gelöscht werden.')
                    db.execute('DELETE FROM playlist_videos WHERE video_id=?', (report['video_id'],))
                    db.execute('DELETE FROM video_reactions WHERE video_id=?', (report['video_id'],))
                    db.execute('DELETE FROM video_views WHERE video_id=?', (report['video_id'],))
                    db.execute('DELETE FROM comment_reactions WHERE comment_id IN (SELECT id FROM video_comments WHERE video_id=?)', (report['video_id'],))
                    db.execute('DELETE FROM video_comments WHERE video_id=?', (report['video_id'],))
                    db.execute('DELETE FROM videos WHERE id=?', (report['video_id'],))
                elif item and action == 'release':
                    db.execute('UPDATE videos SET visibility=? WHERE id=?', ('public', report['video_id']))
            db.execute('UPDATE content_reports SET status=?,moderator_note=? WHERE id=?', ('resolved', note.strip(), report_id))
            label = {'edit':'bearbeitet', 'release':'geprüft und freigegeben', 'delete':'entfernt'}[action]
            db.execute('INSERT INTO notifications(user_id,message) VALUES (?,?)', (report['user_id'], f'Deine Meldung #{report_id} wurde geprüft: Der Inhalt wurde {label}.'))
            if item and item['user_id'] != report['user_id']:
                db.execute('INSERT INTO notifications(user_id,message) VALUES (?,?)', (item['user_id'], f'Ein gemeldeter Inhalt wurde von der Moderation {label}.'))
        if kind == 'video' and action == 'delete' and item:
            video_id = report['video_id']
            if re.fullmatch(r'[a-f0-9]{32}', video_id):
                if re.fullmatch(re.escape(video_id) + r'\.(mp4|webm)', item['filename']):
                    (Path('/data/videos') / item['filename']).unlink(missing_ok=True)
                for image in Path('/data/images').glob(video_id + '-*.jpg'):
                    if re.fullmatch(re.escape(video_id) + r'-(?:[0-2]|[a-f0-9]{32})\.jpg', image.name):
                        image.unlink(missing_ok=True)
        return RedirectResponse(prefix + '/moderation?kind=' + kind, status_code=303)

    @app.post('/moderation/{report_id}/resolve')
    def resolve(report_id: int, request: Request, note: str = Form(''), kind: str = Form('video')):
        user = signed_in(request)
        if request.session.get('impersonator_id') or (not user['is_admin'] and request.session.get('admin_until', 0) <= time.time()):
            raise HTTPException(403)
        with database() as db:
            if len(note) > 2000 or kind not in {'video', 'comment', 'channel'}:
                raise HTTPException(422)
            result = db.execute("UPDATE content_reports SET status=CASE status WHEN 'open' THEN 'resolved' ELSE 'open' END, moderator_note=? WHERE id=?", (note.strip(), report_id))
            if not result.rowcount:
                raise HTTPException(404)
        return RedirectResponse(prefix + '/moderation?kind=' + kind, status_code=303)
