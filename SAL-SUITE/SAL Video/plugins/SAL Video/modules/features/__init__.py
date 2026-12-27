from . import (
    backups_restore,
    sal_channel_chat,
    sal_comment_manage,
    sal_content_transfer,
    sal_live_bonus,
    sal_notify_bell,
    sal_premieres,
    sal_roadmap,
    sal_social_preview,
    sal_private_share,
    sal_rich_editor,
    sal_smart_comments,
    sal_timeline_preview,
    sal_time_share,
    sal_video_preview,
    sal_virtual_community,
    sal_welcome,
)

FEATURES = (
    backups_restore,
    sal_channel_chat,
    sal_comment_manage,
    sal_content_transfer,
    sal_live_bonus,
    sal_notify_bell,
    sal_premieres,
    sal_roadmap,
    sal_social_preview,
    sal_private_share,
    sal_rich_editor,
    sal_smart_comments,
    sal_timeline_preview,
    sal_time_share,
    sal_video_preview,
    sal_virtual_community,
    sal_welcome,
)

def render_features(html, request, database, prefix):
    """Enrich an HTML page in the existing shell pass, never buffer a media response."""
    from module_manager import get_disabled_modules

    path = request.scope["path"]
    if prefix and (path == prefix or path.startswith(prefix + "/")):
        path = path[len(prefix):] or "/"
    disabled = getattr(request.state, "disabled_video_modules", None)
    if disabled is None:
        with database() as db:
            disabled = get_disabled_modules(db)
    admin = path == "/admin"
    signed_in = bool(request.cookies.get("sal_video_session"))

    def enabled(feature):
        return feature.FEATURE_META["id"] not in disabled and not feature._is_excluded_path(path, prefix)

    if admin and "backups_restore" not in disabled:
        html = backups_restore._inject_admin_nav_link(html, prefix)
    if signed_in and enabled(sal_channel_chat):
        html = sal_channel_chat._inject_assets(html, prefix)
    if signed_in and enabled(sal_content_transfer):
        html = sal_content_transfer._inject_html(html, prefix, admin)
    if signed_in and enabled(sal_notify_bell):
        html = sal_notify_bell._inject_assets(html, prefix)
    if enabled(sal_premieres) and ("upload-dialog" in html or "data-watch-video-id" in html):
        html = sal_premieres._inject_assets(html, prefix)
    if enabled(sal_roadmap):
        html = sal_roadmap._inject_assets(html, prefix, admin)
    if enabled(sal_social_preview):
        try:
            html = sal_social_preview.render_metadata(html, prefix, request.scope, database)
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Social-Vorschau konnte nicht erstellt werden")
    if "sal_time_share" not in disabled and path.startswith("/watch/") and path.count("/") == 2:
        html = sal_time_share._inject_assets(html, prefix)
    if enabled(sal_video_preview) and ("studio-table" in html or "edit-video" in html):
        html = sal_video_preview._inject_assets(html, prefix)
    if enabled(sal_virtual_community):
        html = sal_virtual_community._inject_assets(html, prefix, admin)
    if (signed_in or admin) and enabled(sal_welcome):
        html = sal_welcome._inject_assets(html, prefix, admin)
    if enabled(sal_private_share) and ("studio-row-actions" in html or "data-watch-video-id" in html):
        html = sal_private_share._inject_assets(html, prefix)
    if enabled(sal_rich_editor):
        html = sal_rich_editor._inject_assets(html, prefix)
    if enabled(sal_smart_comments) and ("data-watch-video-id" in html or "video-description" in html):
        html = sal_smart_comments._inject_assets(html, prefix)
    if enabled(sal_timeline_preview) and any(key in html for key in ("main-player", "watch-player", "studio-table")):
        html = sal_timeline_preview._inject_assets(html, prefix)
    if enabled(sal_comment_manage) and 'id="comments"' in html:
        html = sal_comment_manage._inject_assets(html, prefix)
    if enabled(sal_live_bonus) and ("data-live-studio" in html or "data-live-chat" in html):
        html = sal_live_bonus._inject_assets(html, prefix)
    return html
