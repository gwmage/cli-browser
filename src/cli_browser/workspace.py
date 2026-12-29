import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from time import time
from uuid import uuid4

_LEASE_SECONDS = 180


class WorkspaceError(ValueError):
    pass


def _now() -> int:
    return int(time())


class Workspace:
    def __init__(self, directory: Path):
        self.directory = directory.expanduser().absolute()
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.database = self.directory / "workspace.sqlite3"
        self.database.touch(mode=0o600, exist_ok=True)
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, body TEXT, updated INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS memory (name TEXT PRIMARY KEY, content TEXT, updated INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS memory_vectors (name TEXT, model TEXT, fingerprint TEXT, "
                       "vectors TEXT, PRIMARY KEY (name, model))")
            db.execute("CREATE TABLE IF NOT EXISTS routines (name TEXT PRIMARY KEY, body TEXT, due INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS sync_state (remote TEXT PRIMARY KEY, snapshot TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS messenger_events (event TEXT PRIMARY KEY, task_id TEXT NOT NULL)")

    @contextmanager
    def _db(self, *, write: bool = False):
        with closing(sqlite3.connect(self.database, timeout=10)) as db, db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def _task(db: sqlite3.Connection, task_id: str) -> dict:
        row = db.execute("SELECT body, updated FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise WorkspaceError(f"Task {task_id} does not exist.")
        return json.loads(row[0]) | {"updated": row[1]}

    @staticmethod
    def _save(db: sqlite3.Connection, task: dict) -> None:
        updated = _now()
        task["updated"] = updated
        db.execute("INSERT OR REPLACE INTO tasks VALUES (?, ?, ?)", (task["id"], json.dumps(task), updated))

    @staticmethod
    def _new(prompt: str, config: dict) -> dict:
        if not prompt.strip():
            raise WorkspaceError("Enter a task prompt.")
        return {
            "id": uuid4().hex, "prompt": prompt, "config": config, "status": "queued", "owner": None,
            "stop": False, "inbox": [], "pending_call": None, "answer": None, "error": None,
            "messages": [{"role": "user", "content": prompt}],
        }

    def create(self, prompt: str, config: dict) -> dict:
        task = self._new(prompt, config)
        with self._db(write=True) as db:
            self._save(db, task)
        return task

    def create_for_event(self, event: str, prompt: str, config: dict) -> dict | None:
        with self._db(write=True) as db:
            if db.execute("SELECT 1 FROM messenger_events WHERE event = ?", (event,)).fetchone():
                return None
            task = self._new(prompt, config)
            self._save(db, task)
            db.execute("INSERT INTO messenger_events VALUES (?, ?)", (event, task["id"]))
            return task

    def task(self, task_id: str) -> dict:
        with self._db() as db:
            return self._task(db, task_id)

    def list_tasks(self, limit: int = 20) -> dict:
        if not 1 <= limit <= 100:
            raise WorkspaceError("Task listing limit must be between 1 and 100.")
        with self._db() as db:
            rows = db.execute("SELECT body FROM tasks ORDER BY updated DESC, rowid DESC LIMIT ?", (limit,))
            return {"tasks": [{key: task[key] for key in ("id", "prompt", "status", "updated", "answer")}
                              for (body,) in rows for task in [json.loads(body)]]}

    def claim(self, task_id: str) -> dict:
        with self._db(write=True) as db:
            task = self._task(db, task_id)
            if task["status"] == "completed":
                raise WorkspaceError("This task is complete. Send a follow-up with session steer before resuming.")
            if task["status"] == "running" and _now() - task["updated"] < _LEASE_SECONDS:
                raise WorkspaceError("Another process is running that task.")
            task.update(status="running", owner=uuid4().hex, stop=False, error=None)
            self._save(db, task)
        return task

    def checkpoint(self, task: dict, *, collect_input: bool = False) -> bool:
        with self._db(write=True) as db:
            stored = self._task(db, task["id"])
            if stored["owner"] != task["owner"]:
                raise WorkspaceError("This process no longer owns the task.")
            task.update(stop=stored["stop"], inbox=stored["inbox"])
            if task["status"] == "completed":
                if task["stop"]:
                    task["status"] = "paused"
                elif task["inbox"]:
                    task["status"] = "running"
            if collect_input and not task["stop"]:
                task["messages"].extend({"role": "user", "content": message} for message in task["inbox"])
                task["inbox"] = []
            self._save(db, task)
        return task["stop"]

    def steer(self, task_id: str, message: str) -> dict:
        if not message.strip():
            raise WorkspaceError("Enter a follow-up instruction.")
        with self._db(write=True) as db:
            task = self._task(db, task_id)
            task["inbox"].append(message)
            if task["status"] == "completed":
                task["status"] = "paused"
            self._save(db, task)
        return {"id": task_id, "status": task["status"], "queued": len(task["inbox"])}

    def stop(self, task_id: str) -> dict:
        with self._db(write=True) as db:
            task = self._task(db, task_id)
            if task["status"] == "running":
                task["stop"] = True
            elif task["status"] == "queued":
                task["status"] = "paused"
            self._save(db, task)
        return {"id": task_id, "status": task["status"], "stop_requested": task["stop"]}

    def remember(self, name: str, content: str) -> dict:
        if not name.strip() or not content.strip():
            raise WorkspaceError("Memory entries need both a name and content.")
        with self._db(write=True) as db:
            db.execute("INSERT OR REPLACE INTO memory VALUES (?, ?, ?)", (name, content, _now()))
            db.execute("DELETE FROM memory_vectors WHERE name = ?", (name,))
        return {"name": name, "saved": True}

    def forget(self, name: str) -> dict:
        with self._db(write=True) as db:
            removed = db.execute("DELETE FROM memory WHERE name = ?", (name,)).rowcount
            db.execute("DELETE FROM memory_vectors WHERE name = ?", (name,))
        return {"name": name, "removed": bool(removed)}

    def search_memory(self, query: str, limit: int = 10) -> dict:
        if not 1 <= limit <= 50:
            raise WorkspaceError("Memory listing limit must be between 1 and 50.")
        terms = query.casefold().split()
        with self._db() as db:
            rows = db.execute("SELECT name, content FROM memory ORDER BY updated DESC, name")
            matches = []
            for name, content in rows:
                searchable = f"{name}\n{content}".casefold()
                if all(term in searchable for term in terms):
                    matches.append({"name": name, "content": content})
                    if len(matches) == limit:
                        break
        return {"entries": matches}

    def embedding_notes(self, model: str) -> list[tuple]:
        with self._db() as db:
            return db.execute("SELECT m.name, m.content, v.fingerprint, v.vectors FROM memory m "
                              "LEFT JOIN memory_vectors v ON m.name = v.name AND v.model = ? ORDER BY m.name", (model,)).fetchall()

    def save_note_vectors(self, model: str, note: str, content: str, fingerprint: str, vectors: list) -> None:
        with self._db(write=True) as db:
            if db.execute("SELECT 1 FROM memory WHERE name = ? AND content = ?", (note, content)).fetchone():
                db.execute("INSERT OR REPLACE INTO memory_vectors VALUES (?, ?, ?, ?)",
                           (note, model, fingerprint, json.dumps(vectors)))

    def add_routine(self, name: str, every: int, prompt: str, config: dict) -> dict:
        if not name.strip() or not prompt.strip() or every < 1:
            raise WorkspaceError("Routines need a name, prompt, and interval of at least one minute.")
        routine = {"name": name, "prompt": prompt, "interval_minutes": every, "config": config,
                   "enabled": True, "last_task": None, "next_run": _now() + every * 60}
        with self._db(write=True) as db:
            if db.execute("SELECT 1 FROM routines WHERE name = ?", (name,)).fetchone():
                raise WorkspaceError(f"Routine {name} already exists.")
            self._save_routine(db, routine)
        return routine

    @staticmethod
    def _save_routine(db: sqlite3.Connection, routine: dict) -> None:
        due = routine["next_run"] if routine["enabled"] else None
        db.execute("INSERT OR REPLACE INTO routines VALUES (?, ?, ?)", (routine["name"], json.dumps(routine), due))

    def list_routines(self) -> dict:
        with self._db() as db:
            return {"routines": [json.loads(body) for (body,) in db.execute("SELECT body FROM routines ORDER BY name")]}

    def enable_routine(self, name: str, enabled: bool) -> dict:
        with self._db(write=True) as db:
            row = db.execute("SELECT body FROM routines WHERE name = ?", (name,)).fetchone()
            if row is None:
                raise WorkspaceError(f"Routine {name} does not exist.")
            routine = json.loads(row[0])
            if enabled and not routine["enabled"]:
                routine["next_run"] = _now() + routine["interval_minutes"] * 60
            routine["enabled"] = enabled
            self._save_routine(db, routine)
        return routine

    def due_tasks(self, limit: int = 5) -> list[str]:
        now = _now()
        tasks = []
        with self._db(write=True) as db:
            rows = db.execute("SELECT body FROM routines WHERE due <= ? ORDER BY due LIMIT ?", (now, limit)).fetchall()
            for (body,) in rows:
                routine = json.loads(body)
                previous_id = routine["last_task"]
                if previous_id:
                    previous = self._task(db, previous_id)
                    if previous["status"] == "queued" or (
                        previous["status"] == "running" and now - previous["updated"] >= _LEASE_SECONDS
                    ):
                        tasks.append(previous_id)
                        continue
                    if previous["status"] == "running":
                        continue
                task = self._new(routine["prompt"], routine["config"])
                self._save(db, task)
                routine.update(last_task=task["id"], next_run=now + routine["interval_minutes"] * 60)
                self._save_routine(db, routine)
                tasks.append(task["id"])
        return tasks
