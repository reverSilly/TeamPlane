from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    brief TEXT NOT NULL,
    course TEXT NOT NULL DEFAULT '',
    deadline TEXT NOT NULL,
    status TEXT NOT NULL,
    manifest_json TEXT,
    manifest_approved_at TEXT,
    assignment_approved_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS members (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    email TEXT NOT NULL DEFAULT '',
    skills_json TEXT NOT NULL DEFAULT '[]',
    available_hours REAL NOT NULL DEFAULT 8.0,
    preferences_json TEXT NOT NULL DEFAULT '[]',
    evidence_links_json TEXT NOT NULL DEFAULT '[]',
    busy_windows_json TEXT NOT NULL DEFAULT '[]',
    joined_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    manifest_key TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    owner_id TEXT REFERENCES members(id),
    proposed_owner_id TEXT REFERENCES members(id),
    status TEXT NOT NULL,
    dependencies_json TEXT NOT NULL DEFAULT '[]',
    required_skills_json TEXT NOT NULL DEFAULT '[]',
    acceptance_criteria_json TEXT NOT NULL DEFAULT '[]',
    expected_artifacts_json TEXT NOT NULL DEFAULT '[]',
    output_contract_id TEXT,
    estimated_hours REAL NOT NULL DEFAULT 4.0,
    due_at TEXT,
    evidence_due_at TEXT,
    -- Layer 2 execution projection: when an upstream node changes we push a hook
    -- snapshot down and mark the row stale, then the audit agent recomputes it.
    upstream_context_json TEXT NOT NULL DEFAULT '[]',
    projection_stale INTEGER NOT NULL DEFAULT 0,
    projected_seq INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    member_id TEXT NOT NULL REFERENCES members(id),
    filename TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'document',
    content_path TEXT,
    external_uri TEXT,
    sha256 TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_records (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    artifact_id TEXT NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
    state TEXT NOT NULL,
    summary TEXT NOT NULL,
    checks_json TEXT NOT NULL DEFAULT '[]',
    confidence REAL NOT NULL DEFAULT 0.0,
    report TEXT NOT NULL DEFAULT '',
    recommendation TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    reviews_json TEXT NOT NULL DEFAULT '[]',
    actions_taken_json TEXT NOT NULL DEFAULT '[]',
    manual_review_required INTEGER NOT NULL DEFAULT 0,
    review_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS risks (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_id TEXT REFERENCES tasks(id) ON DELETE CASCADE,
    level TEXT NOT NULL,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    options_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS interventions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    risk_id TEXT NOT NULL REFERENCES risks(id) ON DELETE CASCADE,
    member_id TEXT,
    audience TEXT NOT NULL,
    channel TEXT NOT NULL,
    ladder_step INTEGER NOT NULL,
    message TEXT NOT NULL,
    disclosure_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'delivered',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS replan_proposals (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    risk_id TEXT NOT NULL REFERENCES risks(id) ON DELETE CASCADE,
    summary TEXT NOT NULL,
    changes_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'proposed',
    created_at TEXT NOT NULL,
    decided_at TEXT
);

CREATE TABLE IF NOT EXISTS dag_previews (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    action TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    preview_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    decided_at TEXT
);

CREATE TABLE IF NOT EXISTS review_notices (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    member_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    message TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'delivered', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_review_recipient ON review_notices(project_id,member_id);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL DEFAULT 0,
    type TEXT NOT NULL,
    actor TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    state_json TEXT NOT NULL DEFAULT '{}',
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS chat_turns (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    owner_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    question TEXT NOT NULL,
    reply TEXT NOT NULL,
    mode TEXT NOT NULL,
    sources_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_owner ON chat_turns(project_id,owner_id);
CREATE TABLE IF NOT EXISTS chat_shares (
    id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL REFERENCES chat_turns(id) ON DELETE CASCADE,
    body TEXT NOT NULL,
    audience TEXT NOT NULL CHECK(audience IN ('project','selected')),
    recipients_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(turn_id,body,audience,recipients_json)
);

-- 一段对话的记忆索引：超出窗口的旧轮次压成一段摘要，随窗口推进被覆盖。
-- 它属于「一个人在一个项目里的对话」，所以主键是 (project_id, owner_id)。
CREATE TABLE IF NOT EXISTS chat_memory (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    owner_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    summary TEXT NOT NULL DEFAULT '',
    covered INTEGER NOT NULL DEFAULT 0,
    turns INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project_id, owner_id)
);

CREATE TABLE IF NOT EXISTS team_messages (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sender TEXT NOT NULL REFERENCES members(id), recipient TEXT REFERENCES members(id),
    via TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS removed_versions (
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE, version INTEGER NOT NULL,
    PRIMARY KEY(task_id,version)
);
CREATE TABLE IF NOT EXISTS handoff_checks (
    artifact_id TEXT NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
    target_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    member_id TEXT NOT NULL REFERENCES members(id),
    outcome TEXT NOT NULL CHECK(outcome IN ('passed','failed')),
    note TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (artifact_id, target_id)
);

CREATE TABLE IF NOT EXISTS course_assignments (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    course_name TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    canvas_id TEXT,
    due_at TEXT,
    points REAL NOT NULL DEFAULT 0.0,
    rubric_json TEXT NOT NULL DEFAULT '[]',
    answer_key_json TEXT NOT NULL DEFAULT '{}',
    materials_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_assignments_project ON course_assignments(project_id);
CREATE INDEX IF NOT EXISTS idx_assignments_canvas ON course_assignments(canvas_id);

CREATE TABLE IF NOT EXISTS homework_submissions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    assignment_id TEXT NOT NULL REFERENCES course_assignments(id) ON DELETE CASCADE,
    member_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    artifact_id TEXT REFERENCES artifacts(id) ON DELETE SET NULL,
    body TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'submitted',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_submissions_assignment ON homework_submissions(assignment_id);
CREATE INDEX IF NOT EXISTS idx_submissions_member ON homework_submissions(member_id);

CREATE TABLE IF NOT EXISTS grading_records (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    assignment_id TEXT NOT NULL REFERENCES course_assignments(id) ON DELETE CASCADE,
    submission_id TEXT NOT NULL REFERENCES homework_submissions(id) ON DELETE CASCADE,
    state TEXT NOT NULL DEFAULT 'draft',
    reference_only INTEGER NOT NULL DEFAULT 1,
    score REAL,
    report TEXT NOT NULL DEFAULT '',
    rubric_json TEXT NOT NULL DEFAULT '[]',
    guidance TEXT NOT NULL DEFAULT '',
    similar_problems_json TEXT NOT NULL DEFAULT '[]',
    teacher_note TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_grading_submission ON grading_records(submission_id);

CREATE TABLE IF NOT EXISTS skills (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'text',
    scope TEXT NOT NULL DEFAULT 'global',
    project_id TEXT REFERENCES projects(id) ON DELETE CASCADE,
    system_prompt TEXT NOT NULL DEFAULT '',
    tools_json TEXT NOT NULL DEFAULT '[]',
    config_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    builtin INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skills_scope ON skills(scope, project_id);

CREATE TABLE IF NOT EXISTS mcp_servers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    zone TEXT NOT NULL DEFAULT 'custom',
    transport TEXT NOT NULL DEFAULT 'http',
    url TEXT NOT NULL DEFAULT '',
    command TEXT NOT NULL DEFAULT '',
    args_json TEXT NOT NULL DEFAULT '[]',
    env_json TEXT NOT NULL DEFAULT '{}',
    headers_json TEXT NOT NULL DEFAULT '{}',
    tool_allowlist_json TEXT NOT NULL DEFAULT '[]',
    enabled INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'unknown',
    last_error TEXT NOT NULL DEFAULT '',
    builtin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS credentials (
    id TEXT PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    value TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stream_runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    owner TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'copilot',
    request_json TEXT NOT NULL DEFAULT '{}',
    events_json TEXT NOT NULL DEFAULT '[]',
    reply TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_stream_runs_project ON stream_runs(project_id, created_at);

CREATE TABLE IF NOT EXISTS tool_invocations (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    run_id TEXT,
    tool_name TEXT NOT NULL,
    args_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}',
    ok INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tool_invocations_run ON tool_invocations(run_id);

CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    member_id TEXT REFERENCES members(id) ON DELETE CASCADE,
    task_id TEXT REFERENCES tasks(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'info',
    level TEXT NOT NULL DEFAULT 'info',
    title TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    dedupe_key TEXT,
    status TEXT NOT NULL DEFAULT 'unread',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notifications_member ON notifications(project_id, member_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_notifications_dedupe ON notifications(dedupe_key);

CREATE TABLE IF NOT EXISTS plugins (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'channel',
    label TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    config_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'unknown',
    last_error TEXT NOT NULL DEFAULT '',
    builtin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS skill_outputs (
    id TEXT PRIMARY KEY,
    project_id TEXT REFERENCES projects(id) ON DELETE CASCADE,
    skill_name TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'document',
    path TEXT NOT NULL DEFAULT '',
    bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skill_outputs_project ON skill_outputs(project_id, created_at);

CREATE TABLE IF NOT EXISTS mcp_tool_cache (
    id TEXT PRIMARY KEY,
    server_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    schema_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_mcp_tool_cache ON mcp_tool_cache(server_id, tool_name);

CREATE TABLE IF NOT EXISTS plan_proposals (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'manifest',
    title TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'draft',
    source TEXT NOT NULL DEFAULT 'agent',
    author TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    published_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_plan_proposals_project ON plan_proposals(project_id, status);

CREATE TABLE IF NOT EXISTS project_docs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    filename TEXT NOT NULL,
    content_path TEXT,
    content_type TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    uploaded_by TEXT NOT NULL,
    uploaded_by_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_project_docs ON project_docs(project_id, created_at);

CREATE TABLE IF NOT EXISTS deliverables (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_id TEXT,
    title TEXT NOT NULL,
    filename TEXT NOT NULL,
    content_path TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    submitted_by TEXT NOT NULL,
    submitted_by_name TEXT NOT NULL DEFAULT '',
    origin_member_id TEXT,
    origin_member_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    ai_state TEXT NOT NULL DEFAULT '',
    ai_summary TEXT NOT NULL DEFAULT '',
    ai_checks_json TEXT NOT NULL DEFAULT '[]',
    ai_model TEXT NOT NULL DEFAULT '',
    reviewed_by TEXT,
    reviewed_at TEXT,
    review_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_deliverables ON deliverables(project_id, status, created_at);

CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    owner_name TEXT NOT NULL DEFAULT '',
    current_version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_drafts ON drafts(project_id, updated_at);

CREATE TABLE IF NOT EXISTS draft_versions (
    id TEXT PRIMARY KEY,
    draft_id TEXT NOT NULL REFERENCES drafts(id) ON DELETE CASCADE,
    project_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    filename TEXT NOT NULL,
    content_path TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    uploaded_by TEXT NOT NULL,
    uploaded_by_name TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_draft_versions ON draft_versions(draft_id, version);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL DEFAULT 'null',
    updated_at TEXT NOT NULL
);

-- 个人画像：按「人」而不是「项目成员」存，同一个人跨项目只有一份。
-- person_key 由成员名归一化得到；visibility_json 记录哪些字段允许对外公开。
CREATE TABLE IF NOT EXISTS person_profiles (
    person_key TEXT PRIMARY KEY,
    member_name TEXT NOT NULL DEFAULT '',
    info_json TEXT NOT NULL DEFAULT '{}',
    visibility_json TEXT NOT NULL DEFAULT '{}',
    summary TEXT NOT NULL DEFAULT '',
    summary_model TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Agent 画像：用户对每个 agent 的称呼、沟通风格与工作原则，作为它的工作约束。
CREATE TABLE IF NOT EXISTS agent_personas (
    agent_key TEXT PRIMARY KEY,
    call_name TEXT NOT NULL DEFAULT '',
    tone TEXT NOT NULL DEFAULT '',
    principles TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);


-- 项目流水：收支记录，金额一律按「分」存整数，避免浮点误差。
CREATE TABLE IF NOT EXISTS ledger_entries (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'expense',
    category TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    amount_cents INTEGER NOT NULL DEFAULT 0,
    occurred_on TEXT NOT NULL DEFAULT '',
    owner_id TEXT NOT NULL DEFAULT '',
    owner_name TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_by_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 发票/凭证：一条流水可以挂多张，谁都能看，上传者本人与组长能删。
CREATE TABLE IF NOT EXISTS ledger_receipts (
    id TEXT PRIMARY KEY,
    entry_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    content_path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    uploaded_by TEXT NOT NULL DEFAULT '',
    uploaded_by_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ledger_entries_project ON ledger_entries(project_id, occurred_on);
CREATE INDEX IF NOT EXISTS idx_ledger_receipts_entry ON ledger_receipts(entry_id);

-- 对话附件：用户直接拖进对话框的文件。只对上传者与组长可见，
-- Agent 通过 read_upload 按需读正文，不把整份文件塞进提示词。
CREATE TABLE IF NOT EXISTS chat_uploads (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    owner_id TEXT NOT NULL,
    owner_name TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL,
    content_path TEXT,
    content_type TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    extract_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_uploads_project ON chat_uploads(project_id, owner_id, created_at);

-- 文件转发：一个人把一份文件发给组长/组员。同一批发给多人只落一份正文，
-- 每人一条记录，收件箱与共享对话都按这条记录显示下载入口。
CREATE TABLE IF NOT EXISTS file_transfers (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sender_id TEXT NOT NULL,
    sender_name TEXT NOT NULL DEFAULT '',
    recipient_id TEXT NOT NULL,
    recipient_name TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL,
    content_path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'upload',
    source_id TEXT NOT NULL DEFAULT '',
    message_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_file_transfers_project ON file_transfers(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_file_transfers_recipient ON file_transfers(project_id, recipient_id, created_at);

-- 作品提交链：作品先落 artifacts，再自动进草稿库；组长验收通过后由 Agent
-- 整理成成果库条目。这张表把三段串起来，并记录当时用的是哪一版草稿。
CREATE TABLE IF NOT EXISTS submission_links (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    member_id TEXT NOT NULL,
    artifact_id TEXT NOT NULL UNIQUE,
    draft_id TEXT NOT NULL DEFAULT '',
    draft_version INTEGER NOT NULL DEFAULT 0,
    deliverable_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'submitted',
    created_at TEXT NOT NULL,
    approved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_submission_links_project ON submission_links(project_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_submission_links_task ON submission_links(task_id, created_at);
CREATE TRIGGER IF NOT EXISTS supersede_pending_submission AFTER INSERT ON submission_links
BEGIN
    UPDATE submission_links SET status='superseded'
    WHERE task_id=NEW.task_id AND status='submitted' AND artifact_id !=
        (SELECT id FROM artifacts WHERE task_id=NEW.task_id ORDER BY version DESC LIMIT 1);
END;

CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id);
CREATE INDEX IF NOT EXISTS idx_artifacts_task ON artifacts(task_id);
CREATE INDEX IF NOT EXISTS idx_evidence_task ON evidence_records(task_id);
CREATE INDEX IF NOT EXISTS idx_risks_project ON risks(project_id, status);
CREATE INDEX IF NOT EXISTS idx_events_project ON events(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_events_seq ON events(project_id, seq);
"""


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=20)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.executescript(SCHEMA)
            self._migrate(connection)

    @staticmethod
    def _migrate(connection: sqlite3.Connection) -> None:
        """Add columns introduced after the first schema, without losing data."""
        task_columns = {r[1] for r in connection.execute("PRAGMA table_info(tasks)")}
        for name, ddl in {"release_policy": "TEXT NOT NULL DEFAULT 'leader_gate'",
                          "spec_revision": "INTEGER NOT NULL DEFAULT 0"}.items():
            if name not in task_columns:
                connection.execute(f"ALTER TABLE tasks ADD COLUMN {name} {ddl}")
        added = {
            "spec_revision": "INTEGER NOT NULL DEFAULT 0",
            "report": "TEXT NOT NULL DEFAULT ''",
            "recommendation": "TEXT NOT NULL DEFAULT ''",
            "model": "TEXT NOT NULL DEFAULT ''",
            "reviews_json": "TEXT NOT NULL DEFAULT '[]'",
            "actions_taken_json": "TEXT NOT NULL DEFAULT '[]'",
            "manual_review_required": "INTEGER NOT NULL DEFAULT 0",
            "review_reason": "TEXT NOT NULL DEFAULT ''",
        }
        existing = {
            row[1] for row in connection.execute("PRAGMA table_info(evidence_records)")
        }
        for name, ddl in added.items():
            if name not in existing:
                connection.execute(f"ALTER TABLE evidence_records ADD COLUMN {name} {ddl}")

        project_columns = {r[1] for r in connection.execute("PRAGMA table_info(projects)")}
        for name, ddl in {
            "kind": "TEXT NOT NULL DEFAULT 'group'",
            "canvas_course_id": "TEXT",
            "settings_json": "TEXT NOT NULL DEFAULT '{}'",
        }.items():
            if name not in project_columns:
                connection.execute(f"ALTER TABLE projects ADD COLUMN {name} {ddl}")

        task_columns = {r[1] for r in connection.execute("PRAGMA table_info(tasks)")}
        for name, ddl in {
            "task_kind": "TEXT NOT NULL DEFAULT 'group_task'",
            "plan_order": "INTEGER NOT NULL DEFAULT 0",
            "progress_note": "TEXT NOT NULL DEFAULT ''",
            "milestone_at": "TEXT",
            "upstream_context_json": "TEXT NOT NULL DEFAULT '[]'",
            "projection_stale": "INTEGER NOT NULL DEFAULT 0",
            "projected_seq": "INTEGER NOT NULL DEFAULT 0",
        }.items():
            if name not in task_columns:
                connection.execute(f"ALTER TABLE tasks ADD COLUMN {name} {ddl}")

        # v0.8.0: append-only event sourcing needs a per-project monotonic seq so
        # previews can be rejected as stale and two events in the same second
        # still have a deterministic order.
        event_columns = {r[1] for r in connection.execute("PRAGMA table_info(events)")}
        if "seq" not in event_columns:
            connection.execute("ALTER TABLE events ADD COLUMN seq INTEGER NOT NULL DEFAULT 0")
            connection.execute(
                """
                UPDATE events SET seq = (
                    SELECT COUNT(*) FROM events older
                    WHERE older.project_id = events.project_id
                      AND (older.created_at < events.created_at
                           OR (older.created_at = events.created_at AND older.id <= events.id))
                )
                """
            )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_seq ON events(project_id, seq)"
        )

        connection.execute("""UPDATE submission_links SET status='superseded'
            WHERE status='submitted' AND artifact_id IS NOT
            (SELECT id FROM artifacts WHERE task_id=submission_links.task_id ORDER BY version DESC LIMIT 1)""")

        deliverable_columns = {r[1] for r in connection.execute("PRAGMA table_info(deliverables)")}
        for name, ddl in {
            "origin_member_id": "TEXT",
            "origin_member_name": "TEXT NOT NULL DEFAULT ''",
        }.items():
            if name not in deliverable_columns:
                connection.execute(f"ALTER TABLE deliverables ADD COLUMN {name} {ddl}")
