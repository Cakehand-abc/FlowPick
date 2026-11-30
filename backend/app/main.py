import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1 import api_router
from app.core.config import settings
from app.core.database import AsyncSessionLocal, engine
from app.services.email_ingestor import sync_owner_mailbox
from app.services.seed_service import bootstrap_owner_and_defaults

logger = logging.getLogger(__name__)


async def _imap_poll_loop() -> None:
    while True:
        await asyncio.sleep(max(30, settings.IMAP_POLL_INTERVAL_SECONDS))
        await sync_owner_mailbox(AsyncSessionLocal)


@asynccontextmanager
async def lifespan(_: FastAPI):
    poll_task: asyncio.Task[None] | None = None
    if settings.APP_ENV != "test":
        try:
            async with AsyncSessionLocal() as session:
                await bootstrap_owner_and_defaults(session)
        except Exception as exc:
            logger.warning("Startup seed skipped due to database error: %s", exc)
        if settings.IMAP_ENABLED:
            poll_task = asyncio.create_task(_imap_poll_loop())
    try:
        yield
    finally:
        if poll_task is not None:
            poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await poll_task
        await engine.dispose()


def create_app() -> FastAPI:
    application = FastAPI(
        title=settings.APP_NAME,
        version="0.1.0",
        debug=settings.DEBUG,
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.include_router(api_router, prefix=settings.API_V1_PREFIX)
    return application


app = create_app()
