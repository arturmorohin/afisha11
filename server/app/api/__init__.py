"""Маршруты API. Порядок подключения важен: статические пути должны идти раньше путей с параметрами."""
from typing import List

from fastapi import APIRouter


def all_routers() -> List[APIRouter]:
    from . import (admin_audit, admin_dashboard, admin_logs, admin_maintenance, admin_settings, admin_sync, admin_sources, admin_users, auth, catalog, dataio, dictionaries,
                   orders, organizer, personal, profile, reviews, service, sync)

    return [service.router, auth.router, profile.router, personal.router, catalog.router, orders.router, orders.organizer_router,
            organizer.router, dictionaries.router, dataio.router, reviews.router, reviews.moderation, admin_users.router,
            admin_sources.router, admin_settings.router, admin_audit.router, admin_dashboard.router, admin_logs.router, admin_maintenance.router, admin_sync.router, sync.router]
