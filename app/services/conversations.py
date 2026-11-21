"""Private demo threads and author-approved excerpts, scoped to one project."""
from __future__ import annotations

import re
from uuid import NAMESPACE_URL, uuid5

from app.utils import dumps, iso, new_id


class Conversations:
    def __init__(self, repo):
        self.repo = repo

    def member(self, project, owner):
        member = self.repo.require_member(owner)
        if member["project_id"] != project:
            raise PermissionError("该身份不属于当前项目")
        return member

    def history(self, project, owner):
        self.member(project, owner)
        return self.repo._all(
            "SELECT * FROM chat_turns WHERE project_id=? AND owner_id=? ORDER BY rowid",
            (project, owner),
        )

    # ------------------------------------------------------------- 长期记忆
    # 窗口内的原始轮次由 history() 直接读取；窗口外的旧轮次压成一段摘要，
    # 存在 chat_memory 里。摘要按「已覆盖到第几轮」标注，窗口推进时才重算，
    # 因此普通一问一答不会额外产生模型调用。
    def summary(self, project, owner):
        return self.repo._one(
            "SELECT summary, covered, turns, updated_at FROM chat_memory"
            " WHERE project_id=? AND owner_id=?",
            (project, owner),
        )

    def save_summary(self, project, owner, summary, covered, turns):
        self.repo._write(
            """INSERT INTO chat_memory (project_id, owner_id, summary, covered, turns, updated_at)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(project_id, owner_id) DO UPDATE SET
                 summary=excluded.summary, covered=excluded.covered,
                 turns=excluded.turns, updated_at=excluded.updated_at""",
            (project, owner, summary, int(covered), int(turns), iso()),
        )
        return self.summary(project, owner)

    def info(self, project, owner):
        """What the UI tells the user about this thread's memory."""
        self.member(project, owner)
        turns = self.repo._one(
            "SELECT COUNT(*) AS n FROM chat_turns WHERE project_id=? AND owner_id=?",
            (project, owner),
        )
        memo = self.summary(project, owner)
        return {
            "turns": int(turns["n"] if turns else 0),
            "covered": int(memo["covered"]) if memo else 0,
            "summarised": bool(memo and memo["summary"]),
            "updated_at": memo["updated_at"] if memo else None,
        }

    def visible(self, project, owner):
        self.member(project, owner)
        return self.repo._all(
            """SELECT s.id, s.body, s.audience, s.recipients_json, s.created_at,
                      t.owner_id AS author_id, m.name AS author
               FROM chat_shares s JOIN chat_turns t ON t.id=s.turn_id
               JOIN members m ON m.id=t.owner_id
               WHERE t.project_id=? AND (t.owner_id=? OR s.audience='project' OR EXISTS
                    (SELECT 1 FROM json_each(s.recipients_json) WHERE value=?))
               ORDER BY s.rowid DESC""", (project, owner, owner),
        )

    def own_turn(self, project, owner, turn):
        self.member(project, owner)
        row = self.repo._one(
            "SELECT question FROM chat_turns WHERE id=? AND project_id=? AND owner_id=?",
            (turn, project, owner),
        )
        if not row:
            raise PermissionError("请选择自己对话中的消息")
        return row["question"]

    def share(self, project, owner, turn, body, audience, recipients):
        self.own_turn(project, owner, turn)
        body = body.strip()
        if not body:
            raise ValueError("请填写要共享的内容")
        ids = sorted(set(recipients) - {owner})
        if audience == "project" and recipients:
            raise ValueError("全组共享无需指定接收人")
        if audience == "selected" and not ids:
            raise ValueError("请至少选择一位其他成员")
        for member_id in ids:
            self.member(project, member_id)
        self.repo._write(
            """INSERT INTO chat_shares VALUES (?,?,?,?,?,?)
               ON CONFLICT(turn_id,body,audience,recipients_json) DO NOTHING""",
            (new_id("share"), turn, body, audience, dumps(ids), iso()),
        )

    def turn_key(self, project, owner, request_id):
        if not request_id:
            return new_id("turn")
        return "turn_" + uuid5(NAMESPACE_URL, dumps([project, owner, request_id])).hex

    def saved_response(self, turn, question):
        row = self.repo._one("SELECT * FROM chat_turns WHERE id=?", (turn,))
        if not row:
            return None
        if row["question"] != question:
            raise ValueError("请求内容已改变，请重新发送")
        return {"turn_id": turn, "reply": row["reply"], "mode": row["mode"],
                "sources": row["sources"], "grounded": True}

    def save(self, turn, project, owner, question, reply, mode, sources):
        self.repo._write("""INSERT INTO chat_turns VALUES (?,?,?,?,?,?,?,?)
                            ON CONFLICT(id) DO NOTHING""",
                         (turn, project, owner, question, reply, mode, dumps(sources), iso()))
        return self.saved_response(turn, question)


def search_terms(text):
    words = set(re.findall(r"[a-z0-9_]+", text.lower()))
    for run in re.findall(r"[\u3400-\u9fff]+", text):
        words.update(run[i:i+2] for i in range(max(1, len(run)-1)))
    return words


def relevant_notes(notes, question):
    terms = search_terms(question)
    def score(note):
        return (4 if note["author"] in question else 0) + len(terms & search_terms(note["body"]))
    # Stable ordering keeps the newest first for ties and open-ended questions.
    return sorted(notes, key=score, reverse=True)[:6]
