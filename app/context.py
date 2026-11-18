from __future__ import annotations

from dataclasses import dataclass

from app.agents.compiler import ProjectCompiler
from app.agents.graph import ReconcileWorkflow, build_workflow
from app.agents.llm import LLMClient
from app.agents.planner import AssignmentPlanner
from app.config import Settings
from app.db import Database
from app.repository import Repository
from app.services.artifacts import ArtifactService
from app.services.copilot import CopilotService
from app.services.dashboard import DashboardService
from app.services.delivery import DeliveryService


@dataclass
class AppContext:
    settings: Settings
    database: Database
    repo: Repository
    llm: LLMClient
    compiler: ProjectCompiler
    planner: AssignmentPlanner
    workflow: ReconcileWorkflow
    artifacts: ArtifactService
    dashboard: DashboardService
    delivery: DeliveryService
    copilot: CopilotService


def build_context(settings: Settings) -> AppContext:
    database = Database(settings.db_path)
    database.initialize()
    repo = Repository(database)
    llm = LLMClient(settings)
    dashboard = DashboardService(repo)
    return AppContext(
        settings=settings,
        database=database,
        repo=repo,
        llm=llm,
        compiler=ProjectCompiler(repo, llm),
        planner=AssignmentPlanner(repo),
        workflow=build_workflow(repo, settings.artifact_dir, llm),
        artifacts=ArtifactService(repo, settings.artifact_dir),
        dashboard=dashboard,
        delivery=DeliveryService(repo),
        copilot=CopilotService(dashboard, llm),
    )
