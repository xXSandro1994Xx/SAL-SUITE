"""Consistent, accessible engagement counts for video cards."""


def video_metrics(video):
    values = (
        ("Aufrufe", "&#128065;", video["view_count"]),
        ("Likes", "&#128077;", video["like_count"]),
        ("Dislikes", "&#128078;", video["dislike_count"]),
        ("Kommentare", "&#128172;", video["comment_count"]),
    )
    parts = ''.join(
        f'<span class="video-metric" aria-label="{int(value or 0)} {label}" title="{label}">'
        f'<span aria-hidden="true">{icon}</span> <strong>{int(value or 0)}</strong> '
        f'<span class="video-metric-label">{label}</span></span>'
        for label, icon, value in values
    )
    return f'<span class="video-metrics" aria-label="Video-Statistiken">{parts}</span>'
