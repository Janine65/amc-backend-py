"""FastAPI application entry-point for the AMC backend."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from importlib.metadata import distributions
from typing import Literal

import secure
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import (
    PACKAGE_AUTHOR,
    PACKAGE_DESCRIPTION,
    PACKAGE_NAME,
    PACKAGE_VERSION,
    get_config,
    load_params,
)
from app.core.database import database_role_mode, db_session_scope
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.ratelimit import limiter
from app.routers import (
    account,
    adressen,
    anlaesse,
    anmeldungen,
    auth,
    bericht,
    besucher,
    budget,
    clubmeister,
    fiscalyear,
    jahr_freigabe,
    journal,
    journal_receipt,
    kegelkasse,
    kegelmeister,
    kontakte,
    meisterschaft,
    news,
    parameter,
    password_reset,
    public,
    receipt,
    user,
)
from app.routers import (
    file as files_router,
)
from app.utils.besucher import close_geoip, open_geoip, retention_worker

# Logging so früh wie möglich konfigurieren – noch vor App-Erzeugung,
# damit auch Lifespan-/Middleware-Initialisierung die Konfiguration nutzt.
configure_logging()
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
    """Load runtime parameters from the database before serving traffic."""
    logger.info("Starting %s v%s", PACKAGE_NAME, PACKAGE_VERSION)
    if database_role_mode() == "single":
        logger.warning("DATABASE_ROLE_MODE=single: homepage and admin use the same database role")
    await load_params()
    analytics_key = os.environ.get("ANALYTICS_SECRET", "")
    if analytics_key and len(analytics_key) < 32:
        raise RuntimeError("ANALYTICS_SECRET muss mindestens 32 Zeichen enthalten")
    if analytics_key:
        open_geoip()
    else:
        logger.warning("ANALYTICS_SECRET fehlt: detaillierte Besuchererfassung ist deaktiviert")
    cleanup = asyncio.create_task(retention_worker())
    logger.info("Application startup complete")
    try:
        yield
    finally:
        cleanup.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup
        close_geoip()
    logger.info("Application shutdown")


app = FastAPI(
    title=PACKAGE_NAME,
    version=PACKAGE_VERSION,
    description=f"AMC backend (Python port) – maintainer {PACKAGE_AUTHOR}",
    docs_url="/api",
    redoc_url=None,
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)

# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------

cors_origin = os.getenv("CORS_ORIGIN", "*")
allow_origins = [o.strip() for o in cors_origin.split(",") if o.strip()] or ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allow_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(GZipMiddleware, minimum_size=1024)

# Rate limiting (slowapi) — 10/sec, 100/min
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[arg-type]
app.add_middleware(SlowAPIMiddleware)

# Security headers
# CSP locker genug, damit Swagger-UI (Assets von jsdelivr) in /api funktioniert.
_csp = (
    secure.ContentSecurityPolicy()
    .default_src("'self'")
    .script_src("'self'", "https://cdn.jsdelivr.net", "'unsafe-inline'")
    .style_src("'self'", "https://cdn.jsdelivr.net", "'unsafe-inline'")
    .img_src("'self'", "data:", "https://fastapi.tiangolo.com")
    .font_src("'self'", "data:", "https://cdn.jsdelivr.net")
    .connect_src("'self'")
    .object_src("'none'")
)
secure_headers = secure.Secure(
    csp=_csp,
    hsts=secure.StrictTransportSecurity().max_age(31536000),
    referrer=secure.ReferrerPolicy().strict_origin_when_cross_origin(),
    permissions=(secure.PermissionsPolicy().geolocation().microphone().camera()),
    xfo=secure.XFrameOptions().sameorigin(),
    xcto=secure.XContentTypeOptions(),
    coop=secure.CrossOriginOpenerPolicy().same_origin(),
)


@app.middleware("http")
async def set_secure_headers(request: Request, call_next):  # noqa: ANN001
    response = await call_next(request)
    await secure_headers.set_headers_async(response)
    return response


# DB-Session-Middleware: öffnet die Session pro Request und committet VOR dem
# Zurückgeben der Response, damit unmittelbare Folge-GETs die Schreib-Änderungen sehen.
@app.middleware("http")
async def db_session_middleware(request: Request, call_next):  # noqa: ANN001
    async with AsyncExitStack() as stack:
        session: AsyncSession | None = None
        session_role: Literal["admin", "homepage"] | None = None

        async def open_session(role: Literal["admin", "homepage"]) -> AsyncSession:
            nonlocal session, session_role
            if session is None:
                session = await stack.enter_async_context(db_session_scope(role))
                session_role = role
            elif session_role != role:
                raise RuntimeError("A request cannot use both admin and homepage database sessions")
            return session

        request.state.open_db_session = open_session
        response = await call_next(request)
        if session is not None:
            if response.status_code < 400:
                await session.commit()
            else:
                await session.rollback()
        return response


# Exception handlers (DB → HTTP)
register_exception_handlers(app)


# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------

app.include_router(auth.router)
app.include_router(password_reset.router)
app.include_router(parameter.router)
app.include_router(user.router)
app.include_router(account.router)
app.include_router(budget.router)
app.include_router(fiscalyear.router)
app.include_router(journal.router)
app.include_router(journal_receipt.router)
app.include_router(receipt.router)
app.include_router(adressen.router)
app.include_router(anlaesse.router)
app.include_router(meisterschaft.router)
app.include_router(clubmeister.router)
app.include_router(kegelmeister.router)
app.include_router(kegelkasse.router)
app.include_router(files_router.router)
app.include_router(news.router)
app.include_router(bericht.router)
app.include_router(anmeldungen.router)
app.include_router(kontakte.router)
app.include_router(jahr_freigabe.router)
app.include_router(public.router)
app.include_router(besucher.router)


# ---------------------------------------------------------------------------
# Misc endpoints
# ---------------------------------------------------------------------------


def _collect_installed_packages() -> dict[str, str]:
    """Return a sorted mapping of installed distribution names to versions."""
    packages: dict[str, str] = {}
    for dist in distributions():
        name = dist.metadata["Name"]
        if not name:
            continue
        packages[name] = dist.version
    return dict(sorted(packages.items(), key=lambda item: item[0].lower()))


@app.get("/about", tags=["meta"])
async def about() -> JSONResponse:
    return JSONResponse(
        {
            "name": PACKAGE_NAME,
            "version": PACKAGE_VERSION,
            "author": PACKAGE_AUTHOR,
            "description": PACKAGE_DESCRIPTION,
            "dependencies": _collect_installed_packages(),
        }
    )


@app.get("/health", tags=["meta"])
async def health() -> JSONResponse:
    return JSONResponse({"status": "ok"})


# ---------------------------------------------------------------------------
# Uvicorn entry-point
# ---------------------------------------------------------------------------


def main() -> None:  # pragma: no cover - manual entry point
    import uvicorn

    cfg = get_config()
    host = cfg.raw.get("host") or "0.0.0.0"  # nosec B104 - external API
    port = int(cfg.raw.get("node_port") or 3001)
    uvicorn.run("app.main:app", host=host, port=port, reload=False)


if __name__ == "__main__":  # pragma: no cover
    main()
