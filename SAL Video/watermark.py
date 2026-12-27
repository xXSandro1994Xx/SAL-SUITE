from html import escape
from urllib.parse import quote


def watermark_markup(channel, prefix, video_id):
    if not channel or not channel['watermark']:
        return ''
    return (
        f'<a class="video-watermark" href="{prefix}/@{quote(channel["name"])}" '
        f'aria-label="Kanal {escape(channel["title"], quote=True)} öffnen" '
        f'data-video-id="{escape(video_id, quote=True)}" data-mode="{escape(channel["watermark_mode"], quote=True)}" '
        f'data-start="{channel["watermark_start"]}" hidden>'
        f'<img src="{prefix}/channels/{channel["id"]}/watermark?v={quote(channel["watermark"])}" alt=""></a>'
    )


def watermark_assets(prefix):
    return f'<link rel="stylesheet" href="{prefix}/watermark.css"><script src="{prefix}/watermark.js" defer></script>'
