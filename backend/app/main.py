"""
Application entrypoint.

Original Phase 1 wiring is unchanged (the /health route and create_app()
structure). The only additions are:
  1. CORS middleware, so the static frontend can call the API.
  2. Mounting the `analyze` router (backend/app/routes/analyze.py), which is
     purely additive and does not alter any extraction, RAG, RASE, or
     RuleEngine logic.
  3. Serving the frontend/ static site at "/", so the whole app runs from a
     single `uvicorn backend.app.main:app` process.
"""

from __future__ import annotations

import os
import shutil
from importlib import import_module
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.config import get_settings
from backend.tools.logging_config import get_logger

logger = get_logger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIR = REPO_ROOT / "frontend"


def create_app() -> FastAPI:
    settings = get_settings()
    is_prod = "production" in str(getattr(settings, "environment", "")).lower()

    # A fresh serverless instance starts with an empty /tmp, so create the
    # writable dirs up front instead of failing on the first request.
    mis_db = os.getenv("MIS_DB_PATH")
    for d in (getattr(settings, "upload_dir", None), os.path.dirname(mis_db) if mis_db else None):
        if d:
            try:
                Path(d).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logger.warning("could not create %s: %s", d, exc)

    app = FastAPI(
        title=settings.app_name,
        description="Pre-submission advisory system for Indian municipal building regulations.",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "environment": settings.environment}

    @app.get("/health/deep")
    def health_deep() -> dict:
        """Unlike /health, this actually exercises the native deps and the job store."""
        checks: dict = {}
        for mod in ("fitz", "cv2", "numpy", "shapely", "ezdxf", "pytesseract", "PIL"):
            try:
                import_module(mod)
                checks[mod] = "ok"
            except Exception as exc:  # noqa: BLE001
                checks[mod] = f"FAIL: {exc}"
        checks["tesseract_bin"] = shutil.which("tesseract") or "MISSING"
        try:
            from backend.app import job_store

            job_store.save({
                "id": "healthcheck", "status": "done", "created_at": "", "log": [],
                "result": None, "error": None, "source_paths": {},
            })
            checks["job_store_roundtrip"] = "ok" if job_store.load("healthcheck") else "FAIL: saved but not readable"
        except Exception as exc:  # noqa: BLE001
            checks["job_store_roundtrip"] = f"FAIL: {exc}"
        checks["ok"] = not any(str(v).startswith("FAIL") or v == "MISSING" for v in checks.values())
        return checks

    from backend.app.routes.analyze import router as analyze_router

    app.include_router(analyze_router)

    # Regulation upload/ingest needs faiss + sentence-transformers, which the
    # hosted image (requirements-deploy.txt) does not install. In production the
    # router stays mounted (the UI's "Currently indexed" library list reads from
    # it) but anything that is not a read (POST/PUT/PATCH/DELETE) is refused.
    # Set ENABLE_REGULATION_ADMIN=true to allow ingestion (needs the RAG deps).
    from backend.app.routes.regulations import router as regulations_router

    reg_admin = os.getenv("ENABLE_REGULATION_ADMIN", "false" if is_prod else "true").lower() in {"1", "true", "yes"}

    def _read_only_regulations(request: Request) -> None:
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            raise HTTPException(
                status_code=403,
                detail="Regulation ingestion is disabled on the hosted demo.",
            )

    app.include_router(
        regulations_router,
        dependencies=[] if reg_admin else [Depends(_read_only_regulations)],
    )

    # Additive extension layer: triage, interchange (JSON/IFC/BCF), MIS register, site twin.
    if settings.extensions_enabled:
        try:
            from backend.app.routes.extended import router as extended_router

            app.include_router(extended_router)
        except ImportError as exc:  # e.g. ifcopenshell/jsonschema not installed
            logger.warning("extension endpoints disabled: missing dependency (%s). "
                           "pip install -r requirements-interchange.txt", exc)

    # Additive module: BDA court-order compliance register (own router, own SQLite file).
    try:  # [run-copy patch] backend/court_orders is missing from the supplied zip
        from backend.court_orders.router import router as court_orders_router
        app.include_router(court_orders_router)
    except ImportError:
        logger.warning("court_orders package absent from zip; skipped")

    if FRONTEND_DIR.exists():
        app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")

    logger.info("app initialized", extra={"environment": settings.environment})
    return app


app = create_app()