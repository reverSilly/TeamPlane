from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import (
    ledger,
    plan_edit,
    people,
    community,
    compiler,
    files,
    agent_work,
    members,
    profiles,
    projects,
    proposals,
    settings_api,
    sjtu,
    skills,
    stream,
    tasks,
    tools_settings,
    transfers,
    uploads,
)
from app.config import Settings, get_settings
from app.context import build_context
from app.seed import seed_demo
from app.services.onboarding import ensure_project_leaders

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    settings.ensure_directories()
    context = build_context(settings)
    if settings.demo_seed and not context.repo.list_projects():
        seed_demo(context.repo, settings.artifact_dir)
    # 历史遗留的空项目没有组长，组长对话就无处落库；启动时补齐一次。
    ensure_project_leaders(context.repo)

    app = FastAPI(
        title="TeamPlane",
        version="0.8.0",
        description=(
            "A declarative collaboration control plane for human-agent teams. "
            "Evidence over self-reported progress; people over dashboards."
        ),
    )
    app.state.ctx = context
    app.add_middleware(
        CORSMiddleware,
        # Server is meant to run on loopback for a local demo. Only local pages
        # may call it cross-origin; a random website you happen to open cannot
        # read your projects through the browser.
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_origins=[],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(KeyError)
    async def key_error_handler(request: Request, exc: KeyError):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(PermissionError)
    async def permission_error_handler(request: Request, exc: PermissionError):
        return JSONResponse(status_code=403, content={"detail": str(exc)})

    @app.exception_handler(ValueError)
    async def value_error_handler(request: Request, exc: ValueError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    app.include_router(projects.router)
    app.include_router(files.router)
    app.include_router(tasks.router)
    app.include_router(members.router)
    app.include_router(agent_work.router)
    app.include_router(profiles.router)
    app.include_router(compiler.router)
    app.include_router(skills.router)
    app.include_router(tools_settings.router)
    app.include_router(settings_api.router)
    app.include_router(sjtu.router)
    app.include_router(proposals.router)
    app.include_router(community.router)
    app.include_router(people.router)
    app.include_router(plan_edit.router)
    app.include_router(ledger.router)
    app.include_router(uploads.router)
    app.include_router(transfers.router)
    app.include_router(stream.router)

    @app.get("/healthz", tags=["system"])
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "teamplane"}

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app


app = create_app()


def run() -> None:
    import uvicorn

    settings = get_settings()
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=settings.demo_seed)