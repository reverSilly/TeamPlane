from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agents.policy import assert_allowed_route
from app.models import ManifestTask, ProjectManifest
from app.services.channels import ChannelDispatcher, WebInboxChannel


def test_policy_enforces_allowed_routes():
    assert_allowed_route("member", "private")
    assert_allowed_route("leader", "leader_inbox")
    with pytest.raises(ValueError):
        assert_allowed_route("member", "group_chat")


def test_channel_dispatcher_delivers_to_web_inbox():
    dispatcher = ChannelDispatcher([WebInboxChannel()])
    delivered = dispatcher.dispatch({"id": "itv_1", "channel": "private"}, {"id": "mbr_1"})
    assert delivered == ["web_inbox"]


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


def test_mcp_server_exposes_teamplane_identity_and_messages():
    from mcp_server.server import ack_message, list_my_messages, mcp, whoami

    assert mcp.name == "TeamPlane Agent Work"
    identity = whoami()
    assert "member_id" in identity
    assert "scoped" in identity
    assert callable(list_my_messages)
    assert callable(ack_message)
