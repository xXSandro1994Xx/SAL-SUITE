"""Channel discovery and owner-only access rules."""
from fastapi import HTTPException


CHANNEL_VISIBILITY = {
    "public": "Öffentlich",
    "unlisted": "Nicht gelistet – nur per Link",
    "private": "Nur ich",
}


def require_channel_visibility(db, channel_id, user):
    channel = db.execute("SELECT user_id, channel_visibility FROM channels WHERE id=?", (channel_id,)).fetchone()
    if not channel or (channel["channel_visibility"] == "private"
                       and (not user or user["id"] != channel["user_id"])):
        raise HTTPException(404, "Kanal nicht gefunden.")
    return channel["channel_visibility"]
