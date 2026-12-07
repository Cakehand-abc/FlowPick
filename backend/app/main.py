import asyncio
import contextlib
import logging
import time
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.v1 import api_router
from app.core.config import settings
from app.core.constants import SHANGHAI_TZ
from app.core.database import AsyncSessionLocal, engine
from app.core.logging_config import log_event, setup_logging
from app.services.email_ingestor import sync_owner_mailbox
from app.services.invest.dca_sync import run_dca_prebooking
from app.services.invest.nav_sync import settle_pending_lots, sync_active_fund_navs
from app.services.seed_service import bootstrap_owner_and_defaults

logger = logging.getLogger(__name__)


async def _imap_poll_loop() -> None:
    while True:
        await asyncio.sleep(max(30, settings.IMAP_POLL_INTERVAL_SECONDS))
        await sync_owner_mailbox(AsyncSessionLocal)


async def _invest_cron_loop() -> None:
    """Periodic loop: prebook DCA at 08:00 Shanghai, sync NAV every 30m 19:30-23:30 + 08:15."""
    last_dca_date: date | None = None
    last_nav_evening_slot: tuple[date, int, int] | None = None
    last_nav_morning_date: date | None = None
    while True:
        await asyncio.sleep(60)
        now_sh = datetime.now(SHANGHAI_TZ)
        today = now_sh.date()
        if (
            last_dca_date != today
            and (now_sh.hour, now_sh.minute)
            >= (settings.INVEST_DCA_BOOK_HOUR, settings.INVEST_DCA_BOOK_MINUTE)
        ):
            try:
                async with AsyncSessionLocal() as session:
                    await run_dca_prebooking(session, target_date=today)
                last_dca_date = today
            except Exception as exc:
                logger.warning("Invest DCA prebooking cron failed: %s", exc)
        evening_slot = (today, now_sh.hour, now_sh.minute // 30)
        in_evening_window = (19, 30) <= (now_sh.hour, now_sh.minute) <= (23, 30)
        should_sync_evening = in_evening_window and last_nav_evening_slot != evening_slot
        should_sync_morning = (
            last_nav_morning_date != today
            and (now_sh.hour, now_sh.minute) >= (8, 15)
            and (now_sh.hour, now_sh.minute) < (19, 30)
        )
        if should_sync_evening or should_sync_morning:
            try:
                async with AsyncSessionLocal() as session:
                    await sync_active_fund_navs(session)
                    await settle_pending_lots(session)
                if should_sync_evening:
                    last_nav_evening_slot = evening_slot
                else:
                    last_nav_morning_date = today
            except Exception as exc:
                logger.warning("Invest NAV sync cron failed: %s", exc)


@asynccontextmanager
async def lifespan(_: FastAPI):
    poll_task: asyncio.Task[None] | None = None
    invest_cron_task: asyncio.Task[None] | None = None
    if settings.APP_ENV != "test":
        try:
            async with AsyncSessionLocal() as session:
                await bootstrap_owner_and_defaults(session)
        except Exception as exc:
            logger.warning("Startup seed skipped due to database error: %s", exc)
        if settings.IMAP_ENABLED:
            poll_task = asyncio.create_task(_imap_poll_loop())
        if settings.INVEST_CRON_ENABLED:
            invest_cron_task = asyncio.create_task(_invest_cron_loop())
    try:
        yield
    finally:
        if poll_task is not None:
            poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await poll_task
        if invest_cron_task is not None:
            invest_cron_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await invest_cron_task
        await engine.dispose()


def create_app() -> FastAPI:
    setup_logging()
    application = FastAPI(
        title=settings.APP_NAME,
        version="0.1.0",
        debug=settings.DEBUG,
        lifespan=lifespan,
    )

    @application.middleware("http")
    async def log_api_requests(request: Request, call_next):
        if not request.url.path.startswith(settings.API_V1_PREFIX):
            return await call_next(request)
        t0 = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:
            duration_ms = round((time.perf_counter() - t0) * 1000, 1)
            logger.exception(
                "Unhandled exception on %s %s", request.method, request.url.path
            )
            log_event(
                "http",
                "unhandled_exception",
                method=request.method,
                path=request.url.path,
                query=str(request.url.query),
                duration_ms=duration_ms,
                error=str(exc)[:300],
            )
            raise
        duration_ms = round((time.perf_counter() - t0) * 1000, 1)
        log_event(
            "http",
            "request",
            method=request.method,
            path=request.url.path,
            query=str(request.url.query),
            status_code=response.status_code,
            duration_ms=duration_ms,
        )
        return response

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.include_router(api_router, prefix=settings.API_V1_PREFIX)

    web_dir = Path(settings.WEB_DIST_DIR)
    index_file = web_dir / "index.html"
    if web_dir.is_dir() and index_file.is_file():
        assets_dir = web_dir / "assets"
        if assets_dir.is_dir():
            application.mount("/assets", StaticFiles(directory=str(assets_dir)), name="web-assets")

        @application.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str) -> FileResponse:
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not Found")
            candidate = (web_dir / full_path).resolve()
            if (
                full_path
                and candidate.is_relative_to(web_dir.resolve())
                and candidate.is_file()
            ):
                return FileResponse(candidate)
            return FileResponse(
                index_file,
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                    "Pragma": "no-cache",
                    "Expires": "0",
                },
            )

    return application


app = create_app()
