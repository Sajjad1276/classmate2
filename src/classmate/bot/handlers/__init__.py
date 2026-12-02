from aiogram import Router
from classmate.bot.handlers import broadcast, errors, groups, onboarding, owner_reminders, phase1, start, ui, videos


def setup_routers() -> Router:
    root = Router(name="root")
    for router in (
        broadcast.router,
        owner_reminders.router,
        groups.router,
        onboarding.router,
        phase1.router,
        ui.router,
        videos.router,
        start.router,
        errors.router,
    ):
        root.include_router(router)
    return root
