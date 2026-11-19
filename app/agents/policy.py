from __future__ import annotations

# Public comparison creates shame and destroys signal quality.
ALLOWED_CHANNELS = {"private", "leader_inbox"}
ALLOWED_AUDIENCES = {"member", "leader"}


def assert_allowed_route(audience: str, channel: str) -> None:
    if audience not in ALLOWED_AUDIENCES or channel not in ALLOWED_CHANNELS:
        raise ValueError(f"communication policy violation: unsupported route {audience}/{channel}")


def disclosure_for_member(*, reason: str, shared_fields: list[str]) -> dict[str, object]:
    """Record exactly what the leader can see; this object is member-visible."""

    return {
        "member_visible": True,
        "shared_with_leader": shared_fields,
        "private_content_shared": False,
        "reason": reason,
        "policy": "private-first; no public ranking; evidence is not intent",
    }
