from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agents.policy import ALLOWED_AUDIENCES, ALLOWED_CHANNELS, disclosure_for_member
from app.models import DagChangePreview, ManifestTask, ProjectManifest, ReleasePolicy


def test_policy_channels_and_disclosure():
    assert "private" in ALLOWED_CHANNELS
    assert "leader" in ALLOWED_AUDIENCES
    d = disclosure_for_member(reason="sync", shared_fields=["task"])
    assert d["member_visible"] is True


def test_manifest_supports_release_policy():
    m = ProjectManifest(
        title="policy-test",
        deadline="2030-01-01T00:00:00Z",
        tasks=[
            ManifestTask(
                id="T1",
                title="Milestone",
                description="Critical deliverable",
                release_policy=ReleasePolicy.LEADER_GATE,
            )
        ],
    )
    assert m.tasks[0].release_policy == ReleasePolicy.LEADER_GATE
    preview = DagChangePreview(
        id="prev_1",
        project_id="proj_1",
        task_id="tsk_1",
        action="force_approve",
        reason="waive",
        summary="waive downstream",
    )
    assert preview.status == "pending"


def test_manifest_rejects_dependency_cycle():
    with pytest.raises(ValidationError):
        ProjectManifest(
            title="cycle",
            deadline="2030-01-01T00:00:00Z",
            tasks=[
                ManifestTask(id="T1", title="A", description="", depends_on=["T2"]),
                ManifestTask(id="T2", title="B", description="", depends_on=["T1"]),
            ],
        )


def test_manifest_requires_known_contract():
    with pytest.raises(ValidationError):
        ProjectManifest(
            title="contract",
            deadline="2030-01-01T00:00:00Z",
            tasks=[
                ManifestTask(
                    id="T1",
                    title="A",
                    description="",
                    output_contract_id="missing",
                )
            ],
        )


def test_mcp_server_exposes_teamplane_identity():
    from mcp_server.server import mcp

    assert mcp.name == "TeamPlane Agent Work"
