from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from app.models import (
    CommunicationPolicy,
    ContractSpec,
    ManifestDeliverable,
    ManifestTask,
    ProjectManifest,
    ProjectStatus,
    Requirement,
)
from app.repository import Repository
from app.utils import iso, utcnow


def seed_demo(repository: Repository, artifact_dir: Path) -> str | None:
    """Create one realistic, deliberately imperfect demo project.

    The demo includes a contract mismatch, a member-confirmed blocker and a
    workload imbalance so the reconciliation workflow has something meaningful
    to do on the first run.
    """

    if repository.list_projects():
        return repository.list_projects()[0]["id"]

    now = utcnow()
    project = repository.create_project(
        title="城市骑行数据分析",
        brief=(
            "CS337 数据分析课程大作业。三人小组需要使用公开骑行数据完成清洗、"
            "指标计算、交互图表和 8 页报告。评分标准强调可复现性、接口一致性和"
            "对结论局限性的讨论。最终提交代码仓库、数据说明、报告和 5 分钟演示。"
        ),
        course="CS337 数据分析",
        deadline=iso(now + timedelta(days=3)),
        status=ProjectStatus.ACTIVE,
    )
    project_id = project["id"]
    members = {
        "leader": repository.add_member(
            project_id=project_id,
            name="张三",
            role="leader",
            email="leader@example.edu",
            skills=["project management", "writing", "data analysis"],
            available_hours=6,
            preferences=["统筹", "报告"],
            evidence_links=["https://example.edu/portfolio/leader"],
        ),
        "data": repository.add_member(
            project_id=project_id,
            name="李思",
            role="member",
            email="lisi@example.edu",
            skills=["python", "data analysis", "pandas"],
            available_hours=10,
            preferences=["数据清洗", "指标"],
            evidence_links=["https://github.com/example/cycling-eda"],
        ),
        "backend": repository.add_member(
            project_id=project_id,
            name="王博",
            role="member",
            email="wangbo@example.edu",
            skills=["python", "api", "testing"],
            available_hours=9,
            preferences=["接口", "工程"],
        ),
        "design": repository.add_member(
            project_id=project_id,
            name="陈可",
            role="member",
            email="chenke@example.edu",
            skills=["visualization", "design", "presentation"],
            available_hours=6,
            preferences=["可视化", "演示"],
        ),
    }

    # source_ref 必须指向真实存在的材料，否则需求就是无法核对的假指针。
    _write_rubric(artifact_dir, project_id)

    manifest = ProjectManifest(
        title=project["title"],
        course=project["course"],
        summary="把骑行数据加工为可复现的指标、图表和报告，并保持接口字段一致。",
        deadline=now + timedelta(days=3),
        requirements=[
            Requirement(id="R1", title="数据清洗过程可复现", source_ref="rubric.md#p1"),
            Requirement(id="R2", title="指标口径与字段契约一致", source_ref="rubric.md#p2"),
            Requirement(id="R3", title="图表能支持结论且注明局限", source_ref="rubric.md#p3"),
            Requirement(id="R4", title="报告结构完整并逐项回应评分标准", source_ref="rubric.md#p4"),
        ],
        contracts=[
            ContractSpec(
                id="C1",
                name="骑行指标交付契约",
                description="数据任务交给可视化任务的 JSON 结构。",
                producer_task="T2",
                consumer_tasks=["T3"],
                format="json",
                required_fields=["user_id", "started_at", "distance_km"],
            )
        ],
        tasks=[
            ManifestTask(
                id="T1",
                title="清洗口径与字段设计",
                description="确定缺失值、异常行程和字段命名规则，形成数据字典。",
                required_skills=["data analysis", "writing"],
                estimated_hours=3,
                due_at=now - timedelta(hours=20),
                evidence_due_at=now - timedelta(hours=28),
                deliverables=[
                    ManifestDeliverable(id="D1", title="数据字典与清洗记录", artifact_kind="document")
                ],
                acceptance_checks=["说明缺失值处理", "字段命名与契约一致", "保留复现步骤"],
            ),
            ManifestTask(
                id="T2",
                title="指标计算与 JSON 接口",
                description="计算人均里程、时段分布和天气分组指标，输出下游可消费的 JSON。",
                depends_on=["T1"],
                required_skills=["python", "api"],
                estimated_hours=5,
                due_at=now + timedelta(hours=18),
                evidence_due_at=now - timedelta(hours=2),
                deliverables=[
                    ManifestDeliverable(id="D2", title="指标 JSON 样例", artifact_kind="data"),
                    ManifestDeliverable(id="D3", title="计算脚本", artifact_kind="code"),
                ],
                acceptance_checks=["字段符合 C1 契约", "指标有计算说明", "无 TODO 或空实现"],
                output_contract_id="C1",
            ),
            ManifestTask(
                id="T3",
                title="交互图表与验证",
                description="消费 T2 的 JSON，完成两张核心图表和异常值验证记录。",
                depends_on=["T2"],
                required_skills=["visualization", "testing"],
                estimated_hours=4,
                due_at=now + timedelta(hours=36),
                evidence_due_at=now + timedelta(hours=6),
                deliverables=[
                    ManifestDeliverable(id="D4", title="图表与验证记录", artifact_kind="document")
                ],
                acceptance_checks=["图表数据可追溯到 T2", "说明异常值处理", "列出已知局限"],
            ),
            ManifestTask(
                id="T4",
                title="报告整合与演示",
                description="按 Rubric 组织报告，串起问题、方法、证据、局限和演示。",
                depends_on=["T2", "T3"],
                required_skills=["writing", "presentation"],
                estimated_hours=4,
                due_at=now + timedelta(days=3),
                evidence_due_at=now + timedelta(hours=24),
                deliverables=[
                    ManifestDeliverable(id="D5", title="报告初稿", artifact_kind="document"),
                    ManifestDeliverable(id="D6", title="演示提纲", artifact_kind="document"),
                ],
                acceptance_checks=["逐项回应评分标准", "引用图表编号", "说明数据与结论局限"],
            ),
        ],
        deliverables=[
            ManifestDeliverable(id="D0", title="代码与数据说明", artifact_kind="archive"),
            ManifestDeliverable(id="D7", title="最终报告", artifact_kind="document"),
        ],
        communication=CommunicationPolicy(),
    )
    repository.update_project(
        project_id,
        manifest_json=manifest.model_dump_json(),
        manifest_approved_at=iso(now - timedelta(hours=30)),
        assignment_approved_at=iso(now - timedelta(hours=29)),
    )

    task_map: dict[str, dict] = {}
    owners = {"T1": "data", "T2": "backend", "T3": "design", "T4": "leader"}
    statuses = {"T1": "accepted", "T2": "evidence_received", "T3": "blocked", "T4": "assigned"}
    for spec in manifest.tasks:
        task = repository.create_task(
            project_id=project_id,
            manifest_key=spec.id,
            title=spec.title,
            description=spec.description,
            status=statuses[spec.id],
            dependencies=spec.depends_on,
            required_skills=spec.required_skills,
            acceptance_criteria=spec.acceptance_checks,
            expected_artifacts=[item.model_dump() for item in spec.deliverables],
            output_contract_id=spec.output_contract_id,
            estimated_hours=spec.estimated_hours,
            due_at=iso(spec.due_at) if spec.due_at else None,
            evidence_due_at=iso(spec.evidence_due_at) if spec.evidence_due_at else None,
        )
        task = repository.update_task(
            task["id"],
            owner_id=members[owners[spec.id]]["id"],
            proposed_owner_id=members[owners[spec.id]]["id"],
        )
        task_map[spec.id] = task

    artifact_dir.mkdir(parents=True, exist_ok=True)
    _write_artifact(
        repository,
        artifact_dir,
        task=task_map["T1"],
        member_id=members["data"]["id"],
        filename="data_dictionary.md",
        content=(
            "# 骑行数据清洗与字段说明\n\n"
            "## 清洗规则\n"
            "- 删除骑行时长小于 60 秒或大于 4 小时的记录，视为误触或未归还。\n"
            "- 缺失的起终点站点保留为 `unknown`，不参与站点热度排名。\n"
            "- 距离字段统一由米转换为公里，保留三位小数。\n\n"
            "## 数据字典\n"
            "| 字段 | 类型 | 说明 |\n| --- | --- | --- |\n"
            "| user_id | string | 脱敏用户编号 |\n"
            "| started_at | ISO-8601 | 行程开始时间 |\n"
            "| distance_km | number | 行程距离（公里） |\n\n"
            "## 复现\n"
            "运行 `python clean.py --input raw.csv --output clean.parquet`，随机种子固定为 42。\n"
        ),
    )
    _write_artifact(
        repository,
        artifact_dir,
        task=task_map["T2"],
        member_id=members["backend"]["id"],
        filename="metrics_sample.json",
        content=(
            '{\n  "uid": "u-001",\n  "startedAt": "2026-03-18T08:20:00+08:00",\n'
            '  "distance": 3.2,\n  "note": "TODO: confirm aggregation window"\n}\n'
        ),
    )

    accepted_artifact = repository.latest_artifact(task_map["T1"]["id"])
    repository.add_evidence(
        project_id=project_id,
        task_id=task_map["T1"]["id"],
        artifact_id=accepted_artifact["id"],
        state="accepted",
        summary="数据字典覆盖清洗规则、字段契约和复现命令，Leader 已确认通过。",
        report=(
            "### 这份产物现在能支撑什么\n\n"
            "数据字典列出了 uid、startedAt、distance 三个字段的来源与清洗规则，"
            "并附了复现命令。对照任务的三个验收项，都能在文中找到对应段落。\n\n"
            "### 还没看到的部分\n\n"
            "异常值处理只写了“按 3σ 剔除”，没有说明剔除后剩余多少条记录。"
            "这会影响下游 T2 的指标口径。\n\n"
            "以上判断基于文件正文，未参考提交时间。"
        ),
        recommendation="accept",
        model="demo",
        reviews=[
            {
                "criterion": "说明缺失值处理",
                "verdict": "met",
                "quote": "空值按用户维度前向填充，填充率记录在附录 B。",
                "comment": "规则和记录都有，可以复现。",
            },
            {
                "criterion": "字段命名与契约一致",
                "verdict": "partial",
                "quote": "原始字段 uid / startedAt / distance",
                "comment": "文中声明会映射到 user_id / started_at / distance_km，但没给映射表。",
            },
            {
                "criterion": "保留复现步骤",
                "verdict": "met",
                "quote": "python -m scripts.clean --input raw.csv",
                "comment": "命令完整，依赖版本也写了。",
            },
        ],
    )
    repository.add_event(
        project_id=project_id,
        event_type="project.seeded",
        actor="system:demo",
        payload={"note": "Demo includes a contract mismatch and a confirmed blocker."},
    )
    repository.add_event(
        project_id=project_id,
        event_type="blocker.reported",
        actor=f"human:{members['design']['id']}",
        payload={
            "task_id": task_map["T3"]["id"],
            "summary": "等待 T2 的 JSON 字段；当前字段名与数据字典不一致，图表脚本无法读取。",
            "needs_help_with": "字段映射与 Mock 数据",
        },
    )
    return project_id


RUBRIC_DOC = """# CS337 数据分析课程大作业评分标准

每个评分项都可以在需求（requirements）里通过 rubric.md#pN 直接引用。

## p1 数据清洗过程可复现（20%）
说明缺失值、异常行程与重复记录的处理规则，给出可重跑的清洗命令与依赖版本。
只写结论、不给命令或记录的，本项按部分完成处理。

## p2 指标口径与字段契约一致（30%）
所有下游使用的 JSON 必须满足约定的字段名与单位（user_id / started_at / distance_km）。
字段改名需同步提供映射表，否则视为未满足契约。

## p3 图表能支持结论且注明局限（25%）
每张图都要说明它支撑哪个结论、样本量与已知偏差；只放图不解释的不计分。

## p4 报告结构完整并逐项回应评分标准（25%）
报告需包含问题、数据、方法、结果、局限与复现附录，并逐条回应 p1-p3。
"""


def _write_rubric(artifact_dir: Path, project_id: str) -> Path:
    directory = Path(artifact_dir) / project_id
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "rubric.md"
    path.write_text(RUBRIC_DOC, encoding="utf-8")
    return path


def _write_artifact(
    repository: Repository,
    artifact_dir: Path,
    *,
    task: dict,
    member_id: str,
    filename: str,
    content: str,
) -> dict:
    import hashlib

    artifact_id = f"art_seed_{task['manifest_key'].lower()}"
    directory = artifact_dir / task["project_id"] / task["id"]
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{artifact_id}_{filename}"
    path.write_text(content, encoding="utf-8")
    with repository.database.connect() as connection:
        connection.execute(
            """
            INSERT INTO artifacts
              (id, project_id, task_id, member_id, filename, kind, content_path,
               external_uri, sha256, version, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, 1, '{}', ?)
            """,
            (
                artifact_id,
                task["project_id"],
                task["id"],
                member_id,
                filename,
                "document" if filename.endswith(".md") else "data",
                str(path),
                hashlib.sha256(content.encode("utf-8")).hexdigest(),
                iso(),
            ),
        )
    return repository.require_artifact(artifact_id)
