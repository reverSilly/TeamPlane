"""Reconnect stored paths when the entire data folder moved to another computer."""
from pathlib import Path, PureWindowsPath


def reconnect(repo, directory):
    root = Path(directory).resolve()
    with repo.database.connect() as conn:
        for row in conn.execute("SELECT id,project_id,task_id,content_path FROM artifacts WHERE content_path IS NOT NULL").fetchall():
            original = row["content_path"]
            name = PureWindowsPath(original).name
            target = (root / row["project_id"] / row["task_id"] / name).resolve()
            old_path = Path(original).resolve()
            if (target.is_relative_to(root) and old_path != target
                    and (target.is_file() or not old_path.is_relative_to(root))):
                conn.execute("UPDATE artifacts SET content_path=? WHERE id=?", (str(target), row["id"]))
