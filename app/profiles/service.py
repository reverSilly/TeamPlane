from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.profiles.models import MemberProfile, SkillEvidence
from app.profiles.providers import ProfileProviderRegistry
from app.utils import iso, safe_filename


class ProfileService:
    """Stand-alone Member Profile module.

    Decoupled from Core SQLite tables: stores per-project JSON profiles under
    `<artifact_dir>/<project_id>/profiles/<member_id>.json` so every project
    remains self-contained and portable.
    """

    def __init__(
        self,
        artifact_dir: Path,
        providers: ProfileProviderRegistry | None = None,
    ):
        self.artifact_dir = Path(artifact_dir)
        self.providers = providers or ProfileProviderRegistry.default()

    def _profile_dir(self, project_id: str) -> Path:
        return self.artifact_dir / safe_filename(project_id) / "profiles"

    def _profile_path(self, project_id: str, member_id: str) -> Path:
        return self._profile_dir(project_id) / f"{safe_filename(member_id)}.json"

    def get_profile(self, project_id: str, member_id: str) -> MemberProfile | None:
        path = self._profile_path(project_id, member_id)
        if not path.is_file():
            return None
        return MemberProfile.model_validate_json(path.read_text(encoding="utf-8"))

    def list_profiles(self, project_id: str) -> list[MemberProfile]:
        directory = self._profile_dir(project_id)
        if not directory.is_dir():
            return []
        profiles: list[MemberProfile] = []
        for path in sorted(directory.glob("*.json")):
            profiles.append(MemberProfile.model_validate_json(path.read_text(encoding="utf-8")))
        return profiles

    def ingest(
        self,
        *,
        project_id: str,
        member_id: str,
        provider_name: str,
        payload: dict[str, Any],
        display_name: str | None = None,
    ) -> MemberProfile:
        provider = self.providers.get(provider_name)
        extracted = provider.collect(member_id=member_id, payload=payload)

        existing = self.get_profile(project_id, member_id) or MemberProfile(
            member_id=member_id,
            project_id=project_id,
            display_name=display_name or "",
        )
        if display_name:
            existing.display_name = display_name
        if extracted.get("bio"):
            existing.bio = extracted["bio"]
        if extracted.get("available_hours_per_week") is not None:
            existing.available_hours_per_week = float(extracted["available_hours_per_week"])

        # Merge skills by (lowercase skill, source) non-destructively
        merged_skills: dict[tuple[str, str], SkillEvidence] = {
            (s.skill.lower(), s.source.value): s for s in existing.skills
        }
        for skill in extracted.get("skills") or []:
            merged_skills[(skill.skill.lower(), skill.source.value)] = skill
        existing.skills = list(merged_skills.values())

        for role in extracted.get("preferred_roles") or []:
            if role not in existing.preferred_roles:
                existing.preferred_roles.append(role)
        for constraint in extracted.get("constraints") or []:
            if constraint not in existing.constraints:
                existing.constraints.append(constraint)
        existing.external_links.update(extracted.get("external_links") or {})

        snapshot = dict(extracted.get("snapshot") or {"provider": provider_name})
        snapshot["ingested_at"] = iso()
        existing.source_snapshots.append(snapshot)
        existing.updated_at = iso()

        path = self._profile_path(project_id, member_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(existing.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return existing

    def summarize_for_compiler(
        self, project_id: str, members: list[dict[str, Any]] | None = None
    ) -> list[dict[str, Any]]:
        """Read-only summary consumed by Project Compiler during task assignment."""
        by_id = {p.member_id: p for p in self.list_profiles(project_id)}
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for member in members or []:
            mid = member["id"]
            seen.add(mid)
            prof = by_id.get(mid)
            if prof:
                out.append(
                    {
                        "member_id": mid,
                        "name": prof.display_name or member.get("name", ""),
                        "role": member.get("role", "member"),
                        "bio": prof.bio,
                        "skills": [
                            {"skill": s.skill, "level": s.level, "source": s.source.value}
                            for s in prof.skills
                        ],
                        "preferred_roles": prof.preferred_roles,
                        "available_hours_per_week": prof.available_hours_per_week,
                        "constraints": prof.constraints,
                        "external_links": prof.external_links,
                    }
                )
            else:
                out.append(
                    {
                        "member_id": mid,
                        "name": member.get("name", ""),
                        "role": member.get("role", "member"),
                        "bio": "",
                        "skills": [
                            {"skill": s, "level": "familiar", "source": "member_record"}
                            for s in (member.get("skills") or [])
                        ],
                        "preferred_roles": [],
                        "available_hours_per_week": member.get("available_hours", 8.0),
                        "constraints": [],
                        "external_links": {},
                    }
                )
        for mid, prof in by_id.items():
            if mid not in seen:
                out.append(prof.model_dump(mode="json"))
        return out
