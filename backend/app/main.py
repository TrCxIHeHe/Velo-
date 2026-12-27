import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.admin.router import router as admin_router
from app.analytics.router import router as pilot_router
from app.auth.router import router as auth_router
from app.config import settings
from app.core.exceptions import AppException
from app.core.hardware_gate import HardwareGateMiddleware
from app.core.rate_limit import limiter
from app.core.response import error_response, success_response
from app.core.security_headers import SecurityHeadersMiddleware
from app.devices.router import router as devices_router
from app.dock.router import router as dock_router
from app.dock_vision.router import router as dock_vision_router
from app.notifications.router import router as notifications_router
from app.payments.router import router as payments_router
from app.pricing.router import router as pricing_router
from app.ride.router import router as ride_router
from app.wallet.router import router as wallet_router

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Environment and capability modes only — never secret values.
    logger.info("Velo backend starting up — %s", settings.capability_summary())
    yield
    logger.info("Velo backend shutting down")


_HTTP_STATUS_CODES = {
    401: "AUTH_INVALID_TOKEN",
    403: "AUTH_FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
}


def create_app() -> FastAPI:
    app = FastAPI(
        title="Velo — Smart Micromobility API",
        version="1.0.0",
        docs_url="/docs" if settings.ENVIRONMENT != "production" else None,
        redoc_url="/redoc" if settings.ENVIRONMENT != "production" else None,
        lifespan=lifespan,
    )

    # CORS_ORIGINS="*" is dev-only shorthand. Wildcard origin + credentialed
    # requests is a spec violation browsers reject anyway, so credentials are
    # only enabled once real origins are configured.
    origins = settings.cors_origin_list
    is_wildcard = origins == ["*"]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=not is_wildcard,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(SecurityHeadersMiddleware)
    # Outermost: physical-hardware routes are refused before any body is read.
    app.add_middleware(HardwareGateMiddleware)

    app.state.limiter = limiter
    app.add_exception_handler(
        RateLimitExceeded,
        lambda request, exc: error_response("RATE_LIMITED", "Too many requests. Try again shortly.", 429),
    )

    # ── Global exception handlers ───────────────────────────────────────────────
    @app.exception_handler(AppException)
    async def app_exception_handler(request: Request, exc: AppException) -> JSONResponse:
        response = error_response(exc.code, exc.message, exc.http_status)
        for key, value in (getattr(exc, "headers", None) or {}).items():
            response.headers[key] = value
        return response

    # Dependency-raised HTTPExceptions (401/403 from auth dependencies, 404/405
    # from routing) and request-validation errors use the documented envelope
    # instead of FastAPI's default {"detail": ...} shape.
    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail
        if isinstance(detail, dict) and "code" in detail:
            code, message = str(detail["code"]), str(detail.get("message", ""))
        else:
            code = _HTTP_STATUS_CODES.get(exc.status_code, "HTTP_ERROR")
            message = detail if isinstance(detail, str) else "Request failed."
        response = error_response(code, message, exc.status_code)
        for key, value in (exc.headers or {}).items():
            response.headers[key] = value
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Field locations only; input values are never echoed back.
        fields = sorted({".".join(str(p) for p in err.get("loc", ()) if p != "body") for err in exc.errors()})
        message = "Request validation failed" + (f": {', '.join(f for f in fields if f)}" if fields else ".")
        return error_response("VALIDATION_ERROR", message, 422)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled exception on %s %s", request.method, request.url)
        return error_response("INTERNAL_ERROR", "An unexpected error occurred.", 500)

    # ── Health checks ────────────────────────────────────────────────────────────
    # Canonical health endpoint per docs/api/common.md's frozen Phase 1 contract.
    @app.get(f"{settings.API_V1_PREFIX}/health", tags=["health"])
    async def health_v1():
        """Liveness probe. Returns 200 when the service is up."""
        return success_response({"status": "ok"})

    # Unversioned alias — kept for load balancers / uptime checks that expect
    # a bare /health path, and for local smoke checks.
    @app.get("/health", tags=["health"])
    async def health():
        return {"status": "ok"}

    # ── Routers ──────────────────────────────────────────────────────────────────
    app.include_router(auth_router, prefix=settings.API_V1_PREFIX)
    app.include_router(ride_router, prefix=settings.API_V1_PREFIX)
    app.include_router(dock_router, prefix=settings.API_V1_PREFIX)
    app.include_router(wallet_router, prefix=settings.API_V1_PREFIX)
    app.include_router(admin_router, prefix=settings.API_V1_PREFIX)
    app.include_router(devices_router, prefix=settings.API_V1_PREFIX)
    app.include_router(pricing_router, prefix=settings.API_V1_PREFIX)
    app.include_router(payments_router, prefix=settings.API_V1_PREFIX)
    app.include_router(notifications_router, prefix=settings.API_V1_PREFIX)
    app.include_router(dock_vision_router, prefix=settings.API_V1_PREFIX)
    app.include_router(pilot_router, prefix=settings.API_V1_PREFIX)

    return app


app = create_app()
