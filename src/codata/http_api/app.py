from __future__ import annotations

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .common import (
    AuthMiddleware,
    FRONTEND_DIST,
    LocalOriginMiddleware,
    RequestSizeMiddleware,
    SecurityHeadersMiddleware,
    main as _main,
    reconcile_jobs_on_startup,
    settings,
)
from .routers import (
    auth, users, settings as settings_router, keywords, exports, rounds, creators,
    cooperation, leads, dashboard, email_accounts, email_outbox,
    email_templates, email_signature, email_suppressions, misc,
)

app = FastAPI(
    title="Co-data API",
    version="0.2.0",
    docs_url="/docs" if settings.enable_docs else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.enable_docs else None,
)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(AuthMiddleware)
app.add_middleware(LocalOriginMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.allowed_origins),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestSizeMiddleware)

app.on_event("startup")(reconcile_jobs_on_startup)

for router in (
    auth.router, users.router, settings_router.router, keywords.router,
    exports.router, rounds.router, creators.router, cooperation.router,
    leads.router, dashboard.router, email_accounts.router, email_outbox.router,
email_templates.router, email_signature.router,
    email_suppressions.router, misc.router,
):
    app.include_router(router)

if (FRONTEND_DIST / "assets").exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")


@app.get("/{full_path:path}")
def spa(full_path: str = ""):
    if full_path.startswith("api/"):
        raise HTTPException(404, "Not found")
    index = FRONTEND_DIST / "index.html"
    if not index.exists():
        return PlainTextResponse(
            "React frontend is not built. Run: cd frontend && npm install && npm run build",
            status_code=503,
        )
    dist_root = FRONTEND_DIST.resolve()
    candidate = (dist_root / full_path).resolve()
    if full_path and candidate.is_file() and candidate.is_relative_to(dist_root):
        return FileResponse(candidate)
    return FileResponse(index)


def main() -> None:
    _main()
