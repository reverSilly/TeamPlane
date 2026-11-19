from __future__ import annotations

from typing import Any, Protocol

import httpx

from app.profiles.models import ProfileSource, SkillEvidence


class ProfileProvider(Protocol):
    """Pluggable provider for ingesting member capability signals."""

    name: str

    def collect(self, *, member_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...


class ManualProfileProvider:
    name = ProfileSource.MANUAL.value

    def collect(self, *, member_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        skills: list[SkillEvidence] = []
        for raw in payload.get("skills") or []:
            if isinstance(raw, str) and raw.strip():
                skills.append(
                    SkillEvidence(skill=raw.strip(), source=ProfileSource.MANUAL)
                )
            elif isinstance(raw, dict) and raw.get("skill"):
                skills.append(
                    SkillEvidence(
                        skill=str(raw["skill"]).strip(),
                        level=str(raw.get("level") or "familiar"),
                        evidence=str(raw.get("evidence") or ""),
                        source=ProfileSource.MANUAL,
                    )
                )
        return {
            "bio": str(payload.get("bio") or "").strip(),
            "skills": skills,
            "preferred_roles": [
                str(r).strip() for r in (payload.get("preferred_roles") or []) if str(r).strip()
            ],
            "available_hours_per_week": payload.get("available_hours_per_week"),
            "constraints": [
                str(c).strip() for c in (payload.get("constraints") or []) if str(c).strip()
            ],
            "external_links": dict(payload.get("external_links") or {}),
            "snapshot": {"provider": self.name, "raw_keys": sorted(payload.keys())},
        }


class SurveyProfileProvider:
    """Ingests responses from a questionnaire / survey link."""

    name = ProfileSource.SURVEY.value

    def collect(self, *, member_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        answers = payload.get("answers") or {}
        raw_skills = payload.get("skills") or answers.get("skills") or []
        skills: list[SkillEvidence] = []
        for item in raw_skills:
            if isinstance(item, str) and item.strip():
                skills.append(
                    SkillEvidence(
                        skill=item.strip(),
                        evidence="成员问卷自述",
                        source=ProfileSource.SURVEY,
                    )
                )
            elif isinstance(item, dict) and item.get("skill"):
                skills.append(
                    SkillEvidence(
                        skill=str(item["skill"]).strip(),
                        level=str(item.get("level") or "familiar"),
                        evidence=str(item.get("evidence") or "成员问卷自述"),
                        source=ProfileSource.SURVEY,
                    )
                )
        roles = payload.get("preferred_roles") or answers.get("preferred_roles") or []
        constraints = payload.get("constraints") or answers.get("constraints") or []
        hours = payload.get("available_hours_per_week", answers.get("available_hours_per_week"))
        notes = str(payload.get("notes") or answers.get("notes") or "").strip()
        return {
            "bio": notes,
            "skills": skills,
            "preferred_roles": [str(r).strip() for r in roles if str(r).strip()],
            "available_hours_per_week": float(hours) if hours is not None else None,
            "constraints": [str(c).strip() for c in constraints if str(c).strip()],
            "external_links": dict(payload.get("external_links") or {}),
            "snapshot": {
                "provider": self.name,
                "survey_id": payload.get("survey_id") or "",
                "answers": answers,
            },
        }


class GitHubProfileProvider:
    """Infers technical skills and project experience from public GitHub data.

    Accepts either pre-fetched `repos` / `profile` in `payload` (offline/testable)
    or fetches public GitHub REST API endpoints when `fetch_live=True`.
    """

    name = ProfileSource.GITHUB.value

    def collect(self, *, member_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        username = str(payload.get("username") or "").strip().lstrip("@")
        if not username:
            raise ValueError("github provider requires 'username' in payload")

        gh_profile = dict(payload.get("profile") or {})
        repos = list(payload.get("repos") or [])

        if payload.get("fetch_live") and not repos:
            gh_profile, repos = self._fetch_public_github(username)

        lang_counts: dict[str, int] = {}
        topic_counts: dict[str, int] = {}
        repo_names: list[str] = []
        for repo in repos[:30]:
            if not isinstance(repo, dict):
                continue
            if repo.get("name"):
                repo_names.append(str(repo["name"]))
            lang = str(repo.get("language") or "").strip()
            if lang:
                lang_counts[lang] = lang_counts.get(lang, 0) + 1
            for topic in repo.get("topics") or []:
                t = str(topic).strip()
                if t:
                    topic_counts[t] = topic_counts.get(t, 0) + 1

        skills: list[SkillEvidence] = []
        for lang, count in sorted(lang_counts.items(), key=lambda kv: (-kv[1], kv[0])):
            level = "proficient" if count >= 3 else "familiar"
            skills.append(
                SkillEvidence(
                    skill=lang,
                    level=level,
                    evidence=f"GitHub @{username} 公开仓库中出现 {count} 次",
                    source=ProfileSource.GITHUB,
                )
            )
        for topic, count in sorted(topic_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:8]:
            skills.append(
                SkillEvidence(
                    skill=topic,
                    level="familiar",
                    evidence=f"GitHub @{username} 仓库主题标签（{count} 次）",
                    source=ProfileSource.GITHUB,
                )
            )

        bio = str(gh_profile.get("bio") or "").strip()
        return {
            "bio": bio,
            "skills": skills,
            "preferred_roles": [],
            "available_hours_per_week": None,
            "constraints": [],
            "external_links": {"github": f"https://github.com/{username}"},
            "snapshot": {
                "provider": self.name,
                "username": username,
                "repo_count": len(repos),
                "sample_repos": repo_names[:10],
            },
        }

    @staticmethod
    def _fetch_public_github(username: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "TeamPlane-Profile"}
        with httpx.Client(timeout=15.0, headers=headers) as client:
            prof_resp = client.get(f"https://api.github.com/users/{username}")
            prof_resp.raise_for_status()
            repos_resp = client.get(
                f"https://api.github.com/users/{username}/repos",
                params={"sort": "updated", "per_page": 30},
            )
            repos_resp.raise_for_status()
            return prof_resp.json(), repos_resp.json()


class ProfileProviderRegistry:
    def __init__(self, providers: list[ProfileProvider] | None = None):
        self._providers: dict[str, ProfileProvider] = {}
        for provider in providers or []:
            self.register(provider)

    @classmethod
    def default(cls) -> "ProfileProviderRegistry":
        return cls([ManualProfileProvider(), SurveyProfileProvider(), GitHubProfileProvider()])

    def register(self, provider: ProfileProvider) -> None:
        self._providers[provider.name] = provider

    def get(self, name: str) -> ProfileProvider:
        if name not in self._providers:
            raise ValueError(f"unsupported profile provider: {name}")
        return self._providers[name]

    def list_names(self) -> list[str]:
        return sorted(self._providers.keys())
