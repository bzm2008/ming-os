"""Small local notebook. A dated task is also a calendar reminder."""
from datetime import datetime
import os
from pathlib import Path
import sqlite3
import stat
import time


class Conflict(Exception):
    """The editor was looking at an older revision."""


def data_path():
    root = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not root.is_absolute():
        root = Path.home() / ".local/share"
    return root / "ming-tools" / "journal.sqlite3"


def local_time(day, hour, minute):
    """Reject dates which do not exist during a daylight saving transition."""
    value = datetime(day.year, day.month, day.day, hour, minute)
    seconds = int(value.timestamp())
    if datetime.fromtimestamp(seconds) != value:
        raise ValueError("这一天没有这个时间，请换个时间。")
    return seconds


class Journal:
    def __init__(self, path):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory = path.parent.lstat()
        if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid() or directory.st_mode & 0o077:
            raise PermissionError("便签目录必须是当前用户的私有文件夹。")
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                    or info.st_mode & 0o077):
                raise PermissionError("便签数据文件的所有者或权限不正确。")
        self.db = sqlite3.connect(path, timeout=1)
        self.db.row_factory = sqlite3.Row
        self.db.create_function("fold", 1, str.casefold)
        with self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS entries (
                    id INTEGER PRIMARY KEY,
                    body TEXT NOT NULL,
                    task INTEGER NOT NULL,
                    done INTEGER NOT NULL DEFAULT 0,
                    archived INTEGER NOT NULL DEFAULT 0,
                    due INTEGER,
                    notified INTEGER NOT NULL DEFAULT 0,
                    edited INTEGER NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS by_due ON entries(due) WHERE due IS NOT NULL;
                CREATE INDEX IF NOT EXISTS by_date ON entries(archived, edited DESC);
            """)

    def fetch(self, key):
        row = self.db.execute("SELECT * FROM entries WHERE id=?", (key,)).fetchone()
        if not row:
            raise Conflict()
        return row

    def create(self, body, *, task=False, due=None):
        if not body.strip():
            raise ValueError("请先输入内容。")
        with self.db:
            key = self.db.execute("INSERT INTO entries(body,task,due,edited) VALUES (?,?,?,?)",
                                  (body, bool(task or due is not None), due, time.time_ns())).lastrowid
            return self.fetch(key)

    def change(self, row, **changes):
        if not changes or changes.keys() - {"body", "task", "done", "archived", "due"}:
            raise ValueError("未知的便签操作。")
        if "due" in changes:
            changes.update(task=True, notified=False)
            if changes["due"] is not None:
                changes["done"] = False
        if "task" in changes and not changes["task"]:
            changes.update(done=False, due=None, notified=False)
        if changes.get("done") and not changes.get("task", row["task"]):
            raise ValueError("只能勾选待办。")
        fields = ", ".join(f"{key}=?" for key in changes)
        with self.db:
            cursor = self.db.execute(
                f"UPDATE entries SET {fields}, edited=?, revision=revision+1 WHERE id=? AND revision=?",
                (*changes.values(), time.time_ns(), row["id"], row["revision"]))
            if cursor.rowcount != 1:
                raise Conflict()
            return self.fetch(row["id"])

    def search(self, group="all", term="", limit=100):
        clauses = ["archived=?"]
        values = [group == "trash"]
        if group == "tasks":
            clauses.append("task=1")
        if term.strip():
            clauses.append("instr(fold(body), ?) > 0")
            values.append(term.strip().casefold())
        # Keep full note bodies out of the navigation list.
        return self.db.execute(f"""
            SELECT id,substr(body,1,160) AS body,task,done,due,edited FROM entries
            WHERE {' AND '.join(clauses)}
            ORDER BY edited DESC LIMIT ?
        """, (*values, limit)).fetchall()

    def month(self, day):
        start = day.replace(day=1)
        end = start.replace(year=start.year + (start.month == 12), month=start.month % 12 + 1)
        return self.db.execute("""
            SELECT * FROM entries WHERE archived=0 AND due>=? AND due<? ORDER BY due,id
        """, (datetime.fromordinal(start.toordinal()).timestamp(),
              datetime.fromordinal(end.toordinal()).timestamp())).fetchall()

    def overdue(self, now):
        return self.db.execute("""
            SELECT count(*) AS total, min(due) AS first_due FROM entries
            WHERE due<=? AND archived=0 AND done=0
        """, (now,)).fetchone()

    def collect_due(self, now):
        """Atomically claim only overdue active tasks. Never include text in notifications."""
        with self.db:
            return [row["id"] for row in self.db.execute("""
                UPDATE entries SET notified=1
                WHERE due<=? AND archived=0 AND done=0 AND notified=0 RETURNING id
            """, (now,))]
