"""Project messages. A null recipient denotes the team room."""
import re

from app.services.conversations import Conversations
from app.utils import new_id, iso


class TeamChat:
    def __init__(self, repo):
        self.repo = repo

    def send(self, project, sender, recipient, body, *, via="member", message_id=None):
        memory = Conversations(self.repo)
        memory.member(project, sender)
        if recipient:
            memory.member(project, recipient)
        body = body.strip()
        if not 1 <= len(body) <= 3000:
            raise ValueError("消息需要 1 至 3000 个字符")
        self.repo._write("""INSERT INTO team_messages VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(id) DO NOTHING""", (message_id or new_id("msg"), project, sender, recipient, via, body, iso()))

    def conversation(self, project, person):
        Conversations(self.repo).member(project, person)
        return self.repo._all("""SELECT x.*, m.name AS author, r.name AS recipient_name
            FROM team_messages x JOIN members m ON m.id=x.sender
            LEFT JOIN members r ON r.id=x.recipient WHERE x.project_id=?
            AND (x.recipient IS NULL OR x.recipient=? OR x.sender=?) ORDER BY x.rowid""",
            (project, person, person))

    def relay(self, project, person, question, turn):
        match = re.fullmatch(r"(?:请)?(?:麻烦你|帮我|帮忙|请你)(?:问问|问一下|询问|问|告诉|转告|联系)\s*(.+)", question)
        if not match:
            return None
        text = match[1]
        people = [m for m in self.repo.list_members(project) if text.startswith(m["name"]) and m["id"] != person]
        if len(people) != 1:
            return "请选择共享对话中的收件人，再写下希望转达的话。"
        target = people[0]
        body = text[len(target["name"]):].lstrip("，,：: ")
        if re.search(r"[。！？!?；;]\s*[^。！？!?；;\s]", body) or re.search(r"(别告诉|不要转|保密|不想让)", body):
            return "这句话里可能包含额外说明。请在共享对话中选择收件人，只填写希望对方看到的文字。"
        if not body or len(body) > 3000:
            return "请写出希望我转达的具体问题。"
        self.send(project, person, target["id"], body, via="agent", message_id="relay_" + turn)
        return f"已替你把「{body}」发给{target['name']}。你可以在共享对话中查看对方回复。"
