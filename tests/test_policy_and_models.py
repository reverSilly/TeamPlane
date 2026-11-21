from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agents.policy import assert_safe_message
from app.models import ManifestTask, ProjectManifest


def test_policy_rejects_shaming_language():
    with pytest.raises(ValueError):
        assert_safe_message("你最近是不是在划水？大家都等你。")
    assert_safe_message("我注意到这一版还缺少字段，可以先上传一个最小样例。")


def test_manifest_rejects_dependency_cycle():
    with pytest.raises(ValidationError):
        ProjectManifest(
            title="cycle",
            deadline="2030-01-01T00:00:00Z",
            tasks=[
                ManifestTask(
                    id="T1",
                    title="A",
                    description="",
                    depends_on=["T2"],
                ),
                ManifestTask(
                    id="T2",
                    title="B",
                    description="",
                    depends_on=["T1"],
                ),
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
