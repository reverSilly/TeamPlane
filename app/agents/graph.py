from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.agents.intervention import InterventionAgent
from app.agents.replanner import Replanner
from app.config import Settings
from app.repository import Repository
from app.services.evidence import EvidenceChecker
from app.services.reconciler import Reconciler
from app.utils import iso


class WorkflowState(TypedDict, total=False):
    project_id: str
    started_at: str
    observations: dict[str, Any]
    audits: list[dict[str, Any]]
    risks: list[dict[str, Any]]
    interventions: list[dict[str, Any]]
    replans: list[dict[str, Any]]
    errors: list[str]


class ReconcileWorkflow:
    """Event-driven reconciliation graph.

    LangGraph supplies the explicit node/edge runtime; the nodes themselves are
    ordinary deterministic services. This keeps the control loop inspectable and
    prevents a model from directly mutating project state.
    """

    def __init__(
        self,
        repository: Repository,
        auditor: EvidenceChecker,
        reconciler: Reconciler,
        intervention: InterventionAgent,
        replanner: Replanner,
    ):
        self.repo = repository
        self.auditor = auditor
        self.reconciler = reconciler
        self.intervention = intervention
        self.replanner = replanner
        self.graph = self._build()

    def _build(self):
        builder = StateGraph(WorkflowState)
        builder.add_node("observe", self.observe)
        builder.add_node("audit_artifacts", self.audit_artifacts)
        builder.add_node("detect_risks", self.detect_risks)
        builder.add_node("intervene", self.intervene)
        builder.add_node("propose_replan", self.propose_replan)
        builder.add_node("finalize", self.finalize)

        builder.add_edge(START, "observe")
        builder.add_edge("observe", "audit_artifacts")
        builder.add_edge("audit_artifacts", "detect_risks")
        builder.add_edge("detect_risks", "intervene")
        builder.add_edge("intervene", "propose_replan")
        builder.add_edge("propose_replan", "finalize")
        builder.add_edge("finalize", END)
        return builder.compile()

    def run(self, project_id: str) -> dict[str, Any]:
        self.repo.require_project(project_id)
        run = self.repo.create_agent_run(project_id)
        initial: WorkflowState = {
            "project_id": project_id,
            "started_at": iso(),
            "errors": [],
        }
        try:
            final = self.graph.invoke(initial, {"recursion_limit": 20})
            self.repo.finish_agent_run(run["id"], "completed", dict(final))
            return final
        except Exception as exc:
            self.repo.finish_agent_run(run["id"], "failed", {"error": str(exc)})
            self.repo.add_event(
                project_id=project_id,
                event_type="workflow.failed",
                actor="agent:reconciler",
                payload={"run_id": run["id"], "error": str(exc)},
            )
            raise

    def observe(self, state: WorkflowState) -> dict[str, Any]:
        project_id = state["project_id"]
        project = self.repo.require_project(project_id)
        tasks = self.repo.list_tasks(project_id)
        return {
            "observations": {
                "project_status": project["status"],
                "counts": self.repo.project_counts(project_id),
                "tasks": [
                    {
                        "id": task["id"],
                        "title": task["title"],
                        "status": task["status"],
                        "owner_id": task["owner_id"],
                        "has_artifact": bool(self.repo.latest_artifact(task["id"])),
                    }
                    for task in tasks
                ],
            }
        }

    def audit_artifacts(self, state: WorkflowState) -> dict[str, Any]:
        audits = self.auditor.read_latest(state["project_id"])
        return {"audits": audits}

    def detect_risks(self, state: WorkflowState) -> dict[str, Any]:
        risks = self.reconciler.scan(state["project_id"])
        return {"risks": risks}

    def intervene(self, state: WorkflowState) -> dict[str, Any]:
        interventions = self.intervention.run(state["project_id"])
        return {"interventions": interventions}

    def propose_replan(self, state: WorkflowState) -> dict[str, Any]:
        replans = self.replanner.propose(state["project_id"])
        return {"replans": replans}

    def finalize(self, state: WorkflowState) -> dict[str, Any]:
        project_id = state["project_id"]
        counts = self.repo.project_counts(project_id)
        self.repo.touch_project(project_id)
        self.repo.add_event(
            project_id=project_id,
            event_type="workflow.completed",
            actor="agent:reconciler",
            payload={
                "audits": len(state.get("audits", [])),
                "risks": len(state.get("risks", [])),
                "interventions": len(state.get("interventions", [])),
                "replans": len(state.get("replans", [])),
                "counts": counts,
            },
        )
        return {
            "observations": {
                **(state.get("observations") or {}),
                "finished_at": iso(),
                "counts": counts,
            }
        }


def build_workflow(
    repository: Repository,
    artifact_dir,
    llm,
    settings: Settings,
    plugin_service=None,
) -> ReconcileWorkflow:
    reconciler = Reconciler(repository, llm, settings)
    return ReconcileWorkflow(
        repository=repository,
        # The auditor owns the write-time hook into Layer 2: after it really moves
        # a node it pushes the new snapshot downstream and marks those rows stale.
        auditor=EvidenceChecker(
            repository,
            artifact_dir,
            llm,
            settings,
            hook_dispatcher=reconciler.propagate_node_hook,
        ),
        reconciler=reconciler,
        intervention=InterventionAgent(repository, llm, settings, plugin_service),
        replanner=Replanner(repository, llm, settings),
    )
