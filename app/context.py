from __future__ import annotations

from dataclasses import dataclass

from app.agents.compiler import ProjectCompiler
from app.agents.graph import ReconcileWorkflow, build_workflow
from app.agents.llm import LLMClient
from app.agents.planner import AssignmentPlanner
from app.agents.replanner import Replanner
from app.compiler.service import CompilerModuleService
from app.config import Settings
from app.db import Database
from app.profiles.service import ProfileService
from app.repository import Repository
from app.services.artifacts import ArtifactService
from app.services.copilot import CopilotService
from app.services.dashboard import DashboardService
from app.services.delivery import DeliveryService
from app.services.evidence import EvidenceChecker
from app.services.reconciler import Reconciler


@dataclass
class AppContext:
    settings: Settings
    database: Database
    repo: Repository
    llm: LLMClient
    compiler: ProjectCompiler
    profiles: ProfileService
    compiler_module: CompilerModuleService
    planner: AssignmentPlanner
    replanner: Replanner
    reconciler: Reconciler
    evidence: EvidenceChecker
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
    dashboard = DashboardService(repo, settings)
    workflow = build_workflow(repo, settings.artifact_dir, llm, settings)
    profiles = ProfileService(settings.artifact_dir)
    compiler_module = CompilerModuleService(
        artifact_dir=settings.artifact_dir,
        llm=llm,
        profiles=profiles,
    )
    return AppContext(
        settings=settings,
        database=database,
        repo=repo,
        llm=llm,
        compiler=ProjectCompiler(repo, llm),
        profiles=profiles,
        compiler_module=compiler_module,
        planner=AssignmentPlanner(repo, llm, settings),
        replanner=workflow.replanner,
        reconciler=workflow.reconciler,
        evidence=workflow.auditor,
        workflow=workflow,
        artifacts=ArtifactService(repo, settings.artifact_dir),
        dashboard=dashboard,
        delivery=DeliveryService(repo, settings.artifact_dir),
        copilot=CopilotService(dashboard, llm),
    )
