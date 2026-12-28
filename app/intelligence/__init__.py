"""SAL AI Intelligence Suite – KI Chat, Langzeitgedächtnis & Coding KI."""
from . import coding_projects, storage
from .router import router


def init() -> None:
    storage.init()
    coding_projects.init()


__all__ = ["coding_projects", "init", "router"]
