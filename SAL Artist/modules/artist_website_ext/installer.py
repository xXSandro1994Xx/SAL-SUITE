"""Zentrale Registrierung aller integrierten Künstler-Website-Erweiterungen."""
from modules.artist_website_ext.common import ensure_all_extension_tables
from modules.artist_website_ext.custom_menu import register_custom_menu_routes
from modules.artist_website_ext.forum import register_forum_routes
from modules.artist_website_ext.header_banner import register_header_banner_routes
from modules.artist_website_ext.kummerkasten import register_kummerkasten_routes
from modules.artist_website_ext.live_embed import register_live_embed_routes
from modules.artist_website_ext.news_pro import register_news_pro_routes


def install_artist_website_extensions(
    app,
    get_db,
    website_manager,
    current_user,
    workspace,
    render_public,
    Artist,
    ArtistWebsite,
):
    gen = get_db()
    db_init = next(gen)
    try:
        ensure_all_extension_tables(db_init)
    finally:
        try:
            gen.close()
        except Exception:
            pass

    register_custom_menu_routes(app, get_db, website_manager)
    register_header_banner_routes(app, get_db, website_manager, workspace, Artist, ArtistWebsite)
    register_live_embed_routes(app, get_db, website_manager, workspace, Artist)
    register_kummerkasten_routes(app, get_db, current_user, workspace, render_public, Artist)
    register_forum_routes(app, get_db, current_user, workspace, render_public, Artist)
    news_pro = register_news_pro_routes(app, get_db, current_user, workspace, render_public, Artist)
    return {"news_pro": news_pro}
