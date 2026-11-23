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
from app.repository_ext import RepositoryV08
from app.services.app_settings import AppSettingsService
from app.services.artifact_paths import reconnect
from app.services.artifacts import ArtifactService
from app.services.community import CommunityService
from app.services.ledger import LedgerService
from app.services.uploads import UploadService
from app.services.transfers import TransferService
from app.services.copilot import CopilotService
from app.services.dashboard import DashboardService
from app.services.delivery import DeliveryService
from app.services.mcp_servers import MCPService
from app.services.personas import AgentPersonaService, PersonService
from app.services.plugins import PluginService
from app.services.plan_editor import upgrade_task_keys
from app.services.proposals import PlanProposalService
from app.services.reconciler import Reconciler
from app.services.skills import SkillService
from app.services.streaming import StreamingService
from app.services.submissions import SubmissionService


@dataclass
class AppContext:
    settings: Settings
    database: Database
    repo: RepositoryV08
    llm: LLMClient
    compiler: ProjectCompiler
    planner: AssignmentPlanner
    replanner: Replanner
    workflow: ReconcileWorkflow
    # Same instance the workflow's auditor is wired to, so a caller outside the
    # graph (an API route, a test) can push a Layer 2 hook without a full run.
    reconciler: Reconciler
    artifacts: ArtifactService
    dashboard: DashboardService
    delivery: DeliveryService
    copilot: CopilotService
    profiles: ProfileService
    compiler_module: CompilerModuleService
    streaming: StreamingService
    # v0.8.0 settings-side services: skills produce files, plugins deliver
    # messages, mcp_servers talks to real external tool servers.
    skills: SkillService
    plugins: PluginService
    mcp_servers: MCPService
    proposals: PlanProposalService
    community: CommunityService
    uploads: UploadService
    ledger: LedgerService
    transfers: TransferService
    # 作品提交链：任务提交区 -> 草稿库 -> 组长审阅 -> 成果库。
    submissions: SubmissionService
    # 设置中心：模型路由与网页偏好的可改层（覆盖 .env，存库，改完即生效）。
    app_settings: AppSettingsService
    # 画像：personas 是用户的协作画像（跨项目一份，逐字段决定是否公开），
    # agent_personas 是用户对每个 agent 的称呼与工作原则。
    personas: PersonService
    agent_personas: AgentPersonaService


def build_context(settings: Settings) -> AppContext:
    database = Database(settings.db_path)
    database.initialize()
    repo = RepositoryV08(database)
    upgrade_task_keys(repo)
    reconnect(repo, settings.artifact_dir)
    # 先把页面里存过的覆盖值套到 Settings 上，再建模型客户端：
    # 否则启动瞬间的 LLMClient 会用旧网关，页面显示的和实际跑的是两套配置。
    app_settings = AppSettingsService(repo, settings)
    app_settings.apply()
    llm = LLMClient(settings)
    app_settings.attach(llm)
    dashboard = DashboardService(repo, settings)
    profiles = ProfileService(settings.artifact_dir)
    plugins = PluginService(repo)
    plugins.ensure_builtin()
    workflow = build_workflow(repo, settings.artifact_dir, llm, settings, plugins)
    skills = SkillService(repo, llm, settings.artifact_dir, settings.export_dir)
    skills.ensure_builtin()
    # 对话助手可以用技能真的产出文件，也可以调外部 MCP 工具（交大应用就在里面），
    # 所以它和设置侧共用同一批服务实例。
    mcp_servers = MCPService(repo)
    # 计划草稿是「agent 想改任务板」的唯一入口：它只写 draft，人点发布才落库。
    proposals = PlanProposalService(repo, llm)
    personas = PersonService(repo, llm)
    agent_personas = AgentPersonaService(repo)
    community = CommunityService(repo, settings.artifact_dir, llm)
    uploads = UploadService(repo, settings.artifact_dir)
    ledger = LedgerService(repo, settings.artifact_dir, llm)
    transfers = TransferService(repo, settings.artifact_dir)
    artifacts = ArtifactService(repo, settings.artifact_dir)
    submissions = SubmissionService(repo, artifacts, community, uploads, llm)
    copilot = CopilotService(
        dashboard, llm, skills=skills, mcp=mcp_servers, plans=proposals,
        personas=personas, agent_personas=agent_personas, community=community, uploads=uploads,
        ledger=ledger, transfers=transfers, submissions=submissions,
    )
    return AppContext(
        settings=settings,
        database=database,
        repo=repo,
        llm=llm,
        compiler=ProjectCompiler(repo, llm),
        planner=AssignmentPlanner(repo, llm, settings),
        replanner=Replanner(repo, llm, settings),
        workflow=workflow,
        reconciler=workflow.reconciler,
        artifacts=artifacts,
        dashboard=dashboard,
        delivery=DeliveryService(repo, settings.artifact_dir),
        copilot=copilot,
        profiles=profiles,
        compiler_module=CompilerModuleService(
            artifact_dir=settings.artifact_dir, llm=llm, profiles=profiles
        ),
        streaming=StreamingService(copilot, dashboard, llm),
        skills=skills,
        plugins=plugins,
        mcp_servers=mcp_servers,
        proposals=proposals,
        community=community,
        uploads=uploads,
        ledger=ledger,
        transfers=transfers,
        submissions=submissions,
        app_settings=app_settings,
        personas=personas,
        agent_personas=agent_personas,
    )
