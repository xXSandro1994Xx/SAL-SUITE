"""Gemeinsame Mitgliedschafts- & Creator-Paket-Übersicht für SAL Music (synchron mit SAL Videos)."""
import json
import os
from typing import Any, Dict, List, Tuple

import httpx
from fastapi import Depends, Request

FALLBACK_PLANS: List[Dict[str, Any]] = [
    {
        "slug": "free",
        "name": "Kostenlos",
        "subtitle": "Für alle Mitglieder",
        "badge_color": "#e5e7eb",
        "price_cents": 0,
        "invite_only": 0,
        "storage_gb": 5,
        "video_limit": 150,
        "channel_limit": 1,
        "max_resolution": "1080p",
        "show_regular_ads": 1,
        "show_premium_ads": 1,
        "movies_access": 0,
        "offline_downloads": 0,
        "allow_paid_ads": 0,
        "allow_channel_memberships": 0,
        "livestream_enabled": 0,
        "livestream_weekly_minutes": 0,
        "livestream_window_start": "00:00",
        "livestream_window_end": "24:00",
    },
    {
        "slug": "premium",
        "name": "Premium",
        "subtitle": "Für Zuschauer, Hörer und kleine Creator",
        "badge_color": "#60a5fa",
        "price_cents": 999,
        "invite_only": 0,
        "storage_gb": 15,
        "video_limit": 500,
        "channel_limit": 3,
        "max_resolution": "1440p",
        "show_regular_ads": 0,
        "show_premium_ads": 1,
        "movies_access": 0,
        "offline_downloads": 1,
        "allow_paid_ads": 0,
        "allow_channel_memberships": 0,
        "livestream_enabled": 0,
        "livestream_weekly_minutes": 0,
        "livestream_window_start": "00:00",
        "livestream_window_end": "24:00",
    },
    {
        "slug": "vip",
        "name": "VIP",
        "subtitle": "Das umfassende Mitgliedschaftspaket",
        "badge_color": "#c084fc",
        "price_cents": 1999,
        "invite_only": 0,
        "storage_gb": 50,
        "video_limit": 2000,
        "channel_limit": 5,
        "max_resolution": "4K",
        "show_regular_ads": 0,
        "show_premium_ads": 1,
        "movies_access": 1,
        "offline_downloads": 1,
        "allow_paid_ads": 0,
        "allow_channel_memberships": 0,
        "livestream_enabled": 0,
        "livestream_weekly_minutes": 0,
        "livestream_window_start": "00:00",
        "livestream_window_end": "24:00",
    },
    {
        "slug": "community_partner",
        "name": "Community Partner",
        "subtitle": "Für ausgewählte Künstler und Projekte",
        "badge_color": "#2dd4bf",
        "price_cents": 0,
        "invite_only": 1,
        "storage_gb": 100,
        "video_limit": 10000,
        "channel_limit": 10,
        "max_resolution": "4K",
        "show_regular_ads": 0,
        "show_premium_ads": 1,
        "movies_access": 1,
        "offline_downloads": 1,
        "allow_paid_ads": 1,
        "allow_channel_memberships": 1,
        "livestream_enabled": 1,
        "livestream_weekly_minutes": 0,
        "livestream_window_start": "00:00",
        "livestream_window_end": "24:00",
    },
]

FALLBACK_ADDONS: List[Dict[str, Any]] = [
    {
        "slug": "creator",
        "name": "Creator",
        "price_cents": 299,
        "extra_storage_gb": 10,
        "extra_videos": 350,
        "extra_channels": 2,
        "max_resolution": "1080p",
        "advanced_stats": 1,
        "allow_paid_ads": 1,
        "allow_channel_memberships": 0,
        "livestream_enabled": 1,
        "livestream_weekly_minutes": 60,
        "livestream_window_start": "10:00",
        "livestream_window_end": "22:00",
    },
    {
        "slug": "creator_plus",
        "name": "Creator Plus",
        "price_cents": 599,
        "extra_storage_gb": 25,
        "extra_videos": 850,
        "extra_channels": 4,
        "max_resolution": "1440p",
        "advanced_stats": 1,
        "allow_paid_ads": 1,
        "allow_channel_memberships": 1,
        "livestream_enabled": 1,
        "livestream_weekly_minutes": 180,
        "livestream_window_start": "08:00",
        "livestream_window_end": "23:59",
    },
    {
        "slug": "creator_pro",
        "name": "Creator Pro",
        "price_cents": 999,
        "extra_storage_gb": 50,
        "extra_videos": 1850,
        "extra_channels": 9,
        "max_resolution": "4K",
        "advanced_stats": 1,
        "allow_paid_ads": 1,
        "allow_channel_memberships": 1,
        "livestream_enabled": 1,
        "livestream_weekly_minutes": 600,
        "livestream_window_start": "00:00",
        "livestream_window_end": "24:00",
    },
]


def _resolve_video_public_url() -> str:
    from app.db import SessionLocal
    from app.models import SiteSettings
    with SessionLocal() as db:
        settings = db.get(SiteSettings, 1)
        return (settings.video_public_url if settings else '') or "https://example.local"


def _fetch_shared_plans() -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], bool]:
    base = os.environ.get("SAL_VIDEO_INTERNAL_URL", "http://sal-videos:8000").strip().rstrip("/")
    try:
        with httpx.Client(timeout=2.5, trust_env=False) as client:
            res = client.get(base + "/internal/platform/membership-plans")
            if res.status_code == 200:
                data = res.json()
                plans = data.get("plans") or []
                addons = data.get("addons") or []
                if plans:
                    return plans, addons, True
    except Exception:
        pass
    return FALLBACK_PLANS, FALLBACK_ADDONS, False


def _eur(cents: int) -> str:
    val = max(0, int(cents or 0))
    return f"{val // 100},{val % 100:02d} €"


def install_memberships_module(app, get_db, current_user, page):
    @app.get("/memberships")
    def music_memberships_page(request: Request):
        user = current_user(request)
        plans, addons, plans_synced = _fetch_shared_plans()
        video_public = _resolve_video_public_url()
        if user:
            is_partner = bool(getattr(user, "is_community_partner", False))
            is_vip = bool(getattr(user, "is_vip", False))
            is_prem = bool(getattr(user, "is_premium", False))
            active_addon = getattr(user, "creator_addon_slug", "") or ""
            # Immer auch den synchronisierten SharedMembership-Stand aus SAL Videos berücksichtigen
            try:
                from sqlalchemy import select as _select
                from app.db import SessionLocal as _SessionLocal
                from app.models import AgencyUserLink as _AgencyUserLink, SharedMembership as _SharedMembership
                with _SessionLocal() as _db:
                    _link = _db.scalar(_select(_AgencyUserLink).where(_AgencyUserLink.music_user_id == user.id))
                    if _link:
                        _shared = _db.get(_SharedMembership, _link.agency_user_id)
                        if _shared:
                            is_partner = is_partner or bool(getattr(_shared, "is_community_partner", False))
                            is_vip = is_vip or bool(getattr(_shared, "is_vip", False))
                            is_prem = is_prem or bool(getattr(_shared, "is_premium", False))
                            if getattr(_shared, "creator_addon_slug", ""):
                                active_addon = str(_shared.creator_addon_slug)
            except Exception:
                pass
            if is_partner:
                active_plan = "Community Partner"
                active_plan_slug = "community_partner"
            elif is_vip:
                active_plan = "VIP"
                active_plan_slug = "vip"
            elif is_prem:
                active_plan = "Premium"
                active_plan_slug = "premium"
            else:
                active_plan = "Kostenlos"
                active_plan_slug = "free"
            can_offline = bool(
                is_prem
                or is_vip
                or is_partner
                or getattr(user, "role", "") == "admin"
            )
        else:
            active_plan = ""
            active_plan_slug = ""
            active_addon = ""
            can_offline = False

        plan_ranks = {"free": 0, "premium": 1, "vip": 2, "community_partner": 3}
        active_plan_rank = plan_ranks.get(active_plan_slug, -1)
        safe_order_m_slug = active_plan_slug if active_plan_slug in {"free", "premium", "vip"} else "free"

        cfg_json = json.dumps(
            {
                "plans": {p["slug"]: p for p in plans if not p.get("invite_only")},
                "addons": {a["slug"]: a for a in addons},
                "active_plan_slug": active_plan_slug,
                "active_plan_rank": active_plan_rank,
                "active_addon_slug": active_addon,
            }
        ).replace("<", "\\u003c")

        return page(
            request,
            "memberships.html",
            plans=plans,
            addons=addons,
            plans_synced=plans_synced,
            eur=_eur,
            active_plan=active_plan,
            active_plan_slug=active_plan_slug,
            active_plan_rank=active_plan_rank,
            plan_ranks=plan_ranks,
            safe_order_m_slug=safe_order_m_slug,
            active_addon=active_addon,
            can_offline=can_offline,
            video_base_url=video_public,
            video_memberships_url=video_public + "/memberships",
            cfg_json=cfg_json,
        )
