"""nexus-backend — FastAPI service holding the agent logic (was n8n nodes).

See api-spec-v0.1.md and ROADMAP.md. n8n is a thin trigger/routing layer;
everything real (classify prompts, SQL, external API calls) lives here.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from . import apps, db, hubctx, scheduler
from .buttons import PgButtonStore
from .config import get_settings
from .notify import PgNotifyLog, default_notifier
from .routers import apps as apps_router
from .routers import family, root, stock
from .routers import scheduler as scheduler_router
from .telegram import TelegramGateway

log = logging.getLogger(__name__)


async def _cancel(task: asyncio.Task | None) -> None:
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.connect()
    settings = get_settings()
    notifier = default_notifier()
    hubctx.set_context(hubctx.HubContext(
        buttons=PgButtonStore(db.get_pool),
        notify_log=PgNotifyLog(db.get_pool),
        notifier=notifier,
    ))
    registry = apps.Registry.from_file(Path(settings.apps_file))
    await registry.refresh()  # an app that's down now is retried lazily
    apps.set_instance(registry)

    gateway = None
    gateway_task = None
    if settings.telegram_bot_token and settings.telegram_gateway_enabled:
        gateway = TelegramGateway(settings.telegram_bot_token, settings.telegram_owner_id)
        gateway_task = asyncio.create_task(gateway.run())
    else:
        log.info("native Telegram gateway off — n8n stays the inbound trigger layer")

    sched = None
    sched_task = None
    if settings.scheduler_enabled:
        sched = scheduler.Scheduler(
            scheduler.load_jobs(Path(settings.schedule_file)), notifier
        )
        scheduler.set_instance(sched)
        sched_task = asyncio.create_task(sched.run())
    try:
        yield
    finally:
        await _cancel(sched_task)
        if sched:
            await sched.aclose()
            scheduler.set_instance(None)
        await _cancel(gateway_task)
        if gateway:
            await gateway.aclose()
        apps.set_instance(None)
        hubctx.set_context(None)
        await db.disconnect()


app = FastAPI(title="nexus-backend", version="0.1.0", lifespan=lifespan)
app.include_router(root.router)
app.include_router(stock.router)
app.include_router(family.router)
app.include_router(scheduler_router.router)
app.include_router(apps_router.router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
