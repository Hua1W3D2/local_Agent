import json
import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from app.errors import AgentError
from domain.run import Run, RunEvent
from domain.session import Session, message_adapter

logger = logging.getLogger(__name__)


class SessionStoreError(AgentError):
    pass


class JsonSessionStore:
    """One atomic JSONL snapshot per session; use one application process."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, threading.RLock] = {}
        self.warnings: list[str] = []

    def _path(self, session_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{32}", session_id):
            raise KeyError(session_id)
        return self.root / f"{session_id}.jsonl"

    def _lock(self, session_id: str) -> threading.RLock:
        return self._locks.setdefault(session_id, threading.RLock())

    def list(self) -> list[Session]:
        sessions = []
        self.warnings = []
        for path in self.root.glob("*.jsonl"):
            try:
                sessions.append(self.load(path.stem))
            except (SessionStoreError, KeyError):
                warning = f"会话文件 {path.name} 无法读取，原文件已保留。"
                self.warnings.append(warning)
                logger.warning(warning)
        return sorted(sessions, key=lambda item: item.updated_at, reverse=True)

    def save(self, session: Session) -> None:
        path = self._path(session.id)
        temporary: str | None = None
        with self._lock(session.id):
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                                 dir=self.root, suffix=".tmp", delete=False) as out:
                    temporary = out.name

                    def write(record: dict) -> None:
                        out.write(json.dumps(record, ensure_ascii=False) + "\n")

                    write({"record": "session", "schema_version": 1,
                           "data": session.model_dump(mode="json", exclude={"messages", "runs"})})
                    for message in session.messages:
                        write({"record": "message", "data": message.model_dump(mode="json")})
                    for run in session.runs:
                        write({"record": "run", "data": run.model_dump(mode="json", exclude={"events"})})
                        for event in run.events:
                            write({"record": "event", "run_id": run.id,
                                   "data": event.model_dump(mode="json")})
                    out.flush()
                    os.fsync(out.fileno())
                for attempt in range(4):
                    try:
                        os.replace(temporary, path)
                        break
                    except PermissionError as exc:
                        # Windows indexers/readers can briefly hold the destination open.
                        # Retry the same atomic replacement, never replay any agent action.
                        if getattr(exc, "winerror", None) not in {5, 32, 33} or attempt == 3:
                            raise
                        time.sleep(.01 * 2 ** attempt)
                temporary = None
            except OSError as exc:
                logger.warning("Session persistence failed: errno=%s winerror=%s",
                               exc.errno, getattr(exc, "winerror", None))
                raise SessionStoreError("会话保存失败，请检查存储目录权限和磁盘空间。") from exc
            finally:
                if temporary is not None:
                    Path(temporary).unlink(missing_ok=True)

    def delete(self, session_id: str) -> None:
        """Unlink this session's history file; report failures before callers remove caches."""
        path = self._path(session_id)
        with self._lock(session_id):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Session deletion failed: errno=%s winerror=%s",
                               exc.errno, getattr(exc, "winerror", None))
                raise SessionStoreError("无法删除本地会话文件，请检查文件权限或占用情况后重试。") from exc

    def load(self, session_id: str) -> Session:
        path = self._path(session_id)
        with self._lock(session_id):
            if not path.exists():
                raise KeyError(session_id)
            try:
                records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                           if line.strip()]
                header = records[0]
                if header["record"] != "session" or header["schema_version"] != 1:
                    raise ValueError("Unsupported session format")
                session = Session.model_validate(header["data"])
                if session.id != session_id:
                    raise ValueError("Session identifier mismatch")
                runs: dict[str, Run] = {}
                for record in records[1:]:
                    if record["record"] == "message":
                        session.messages.append(message_adapter.validate_python(record["data"]))
                    elif record["record"] == "run":
                        run = Run.model_validate(record["data"])
                        runs[run.id] = run
                        session.runs.append(run)
                    elif record["record"] == "event":
                        runs[record["run_id"]].events.append(RunEvent.model_validate(record["data"]))
                    else:
                        raise ValueError("Unknown record")
                return session
            except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
                raise SessionStoreError("会话文件格式无效或无法读取，原文件未修改。") from exc
