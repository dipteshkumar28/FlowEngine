import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import (
    auth,
    automation,
    editor,
    gmail,
    google,
    history,
    invitations,
    notifications,
    profile,
    publication,
    vault,
    workspaces,
)
from app.api import (
    live as live_api,
)
from app.core.branding import PRODUCT_NAME
from app.core.config import settings
from app.core.redis import redis
from app.db.session import engine
from app.email.delivery import email_delivery_state
from app.engine.values import WorkflowError
from app.middleware.editor_body import EditorBodyLimit
from app.models.account import User
from app.models.mail import TransactionalMail
from app.models.workspace import Invitation
from app.monitoring.correlation import request_id
from app.monitoring.metrics import LATENCY, REQUESTS, scrape
from app.websocket.events import bridge

logger = logging.getLogger("flowengine")
logger.setLevel(logging.INFO)
if not logger.handlers:
    logger.addHandler(logging.StreamHandler())
logger.propagate = False


@asynccontextmanager
async def lifespan(_: FastAPI):
    if settings.captcha_status == "unavailable":
        logger.warning("reCAPTCHA configuration unavailable (%s)", settings.captcha_diagnostic)
    publisher = asyncio.create_task(bridge())
    try:
        yield
    finally:
        publisher.cancel()
        await asyncio.gather(publisher, return_exceptions=True)
        await redis.aclose()
        await engine.dispose()


app = FastAPI(title=f"{PRODUCT_NAME} API", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def request_log(request: Request, call_next):
    request.state.request_id = uuid4().hex
    start = time.monotonic()
    correlation = request_id.set(request.state.request_id)
    try:
        response = await call_next(request)
    except Exception as exc:
        logger.error(
            json.dumps(
                {
                    "event": "request_error",
                    "request_id": request.state.request_id,
                    "error": type(exc).__name__,
                }
            )
        )
        response = JSONResponse({"detail": "An unexpected error occurred"}, status_code=500)
    finally:
        request_id.reset(correlation)
    response.headers["X-Request-ID"] = request.state.request_id
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    route = request.scope.get("route")
    if request.url.path != "/metrics":
        name = getattr(route, "path", "unmatched")
        method = (
            request.method
            if request.method in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
            else "OTHER"
        )
        REQUESTS.labels(name, method, response.status_code).inc()
        LATENCY.labels(name, method).observe(time.monotonic() - start)
    logger.info(
        json.dumps(
            {
                "event": "request",
                "request_id": request.state.request_id,
                "method": request.method,
                "route": getattr(route, "path", "unmatched"),
                "status": response.status_code,
                "duration_ms": round((time.monotonic() - start) * 1000, 1),
            }
        )
    )
    return response


app.add_middleware(EditorBodyLimit)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
    allow_headers=["Content-Type", "X-CSRF-Token", "Idempotency-Key"],
)


@app.exception_handler(StarletteHTTPException)
async def http_error(_: Request, exc: StarletteHTTPException):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)


@app.exception_handler(WorkflowError)
async def workflow_error(_: Request, exc: WorkflowError):
    return JSONResponse({"detail": str(exc)}, status_code=422)


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError):
    fields = [{"field": ".".join(map(str, e["loc"])), "message": e["msg"]} for e in exc.errors()]
    return JSONResponse({"detail": "Check the submitted values", "fields": fields}, status_code=422)


@app.exception_handler(IntegrityError)
async def conflict_error(_: Request, exc: IntegrityError):
    state = getattr(exc.orig, "sqlstate", None)
    if state == "23505":
        return JSONResponse({"detail": "This value is already in use"}, status_code=409)
    raise exc


app.add_api_route("/metrics", scrape, methods=["GET"], include_in_schema=False)


@app.get("/health/live")
async def live():
    return {"status": "ok"}


async def database_ready():
    async with engine.connect() as connection:
        await connection.execute(select(User).limit(0))
        await connection.execute(select(Invitation).limit(0))
        await connection.execute(select(TransactionalMail).limit(0))


@app.get("/health/ready")
async def ready():
    checks = {"postgres": database_ready(), "redis": redis.ping()}
    results = await asyncio.gather(
        *(asyncio.wait_for(check, timeout=4) for check in checks.values()), return_exceptions=True
    )
    dependencies = {
        name: "unavailable" if isinstance(result, BaseException) else "ok"
        for name, result in zip(checks, results, strict=True)
    }
    failed = "unavailable" in dependencies.values()
    dependencies["email_delivery"] = email_delivery_state()
    if failed:
        raise HTTPException(503, {"status": "unavailable", **dependencies})
    return {"status": "ok", **dependencies}


for router in (
    auth.router,
    google.router,
    gmail.router,
    history.router,
    live_api.router,
    notifications.router,
    profile.router,
    workspaces.router,
    invitations.router,
    editor.router,
    automation.router,
    publication.router,
    vault.router,
):
    app.include_router(router, prefix="/api/v1")
