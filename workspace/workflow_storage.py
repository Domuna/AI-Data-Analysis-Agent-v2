"""SQLite workflow persistence in the same local database as retained originals."""

from __future__ import annotations

import json
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from workspace.storage import WorkspaceStore
from workspace.tools.contracts import canonical_json
from workspace.workflow import Definition, WorkflowError, checked_definition

MAX_RUN_BYTES = 4 * 1024 * 1024
MAX_WORKFLOWS = 100
MAX_VERSIONS = 50
MAX_RUNS = 500

TABLES = (
    """CREATE TABLE workflows (
           workflow_id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL, description TEXT NOT NULL,
           created_at TEXT NOT NULL, updated_at TEXT NOT NULL
       )""",
    """CREATE TABLE workflow_versions (
           workflow_id TEXT NOT NULL REFERENCES workflows ON DELETE CASCADE,
           version INTEGER NOT NULL CHECK(version > 0), definition_json TEXT NOT NULL,
           source_run_id TEXT, created_at TEXT NOT NULL,
           PRIMARY KEY(workflow_id, version),
           FOREIGN KEY(source_run_id) REFERENCES workflow_runs(run_id) DEFERRABLE INITIALLY DEFERRED
       )""",
    """CREATE TABLE workflow_runs (
           run_id TEXT PRIMARY KEY NOT NULL, workflow_id TEXT NOT NULL, version INTEGER NOT NULL,
           request_id TEXT NOT NULL UNIQUE, request_digest TEXT NOT NULL, dataset_id TEXT NOT NULL,
           origin TEXT NOT NULL CHECK(origin IN ('analysis', 'replay')),
           status TEXT NOT NULL CHECK(status IN ('running', 'completed', 'empty', 'failed')),
           created_at TEXT NOT NULL, finished_at TEXT, payload_json TEXT NOT NULL,
           FOREIGN KEY(workflow_id, version) REFERENCES workflow_versions ON DELETE CASCADE
       )""",
    "CREATE INDEX workflow_run_history ON workflow_runs(workflow_id, version, created_at DESC)",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class WorkflowInfo:
    workflow_id: str
    name: str
    description: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class Version:
    workflow_id: str
    version: int
    definition: Definition
    source_run_id: str | None
    created_at: str


@dataclass(frozen=True)
class RunEntry:
    run_id: str
    workflow_id: str
    version: int
    dataset_id: str
    origin: str
    status: str
    created_at: str
    finished_at: str | None


@dataclass(frozen=True)
class RunRecord:
    entry: RunEntry
    payload: dict


_RUN_COLUMNS = "run_id, workflow_id, version, dataset_id, origin, status, created_at, finished_at"


def _metadata(name: str, description: str):
    if (not isinstance(name, str) or not isinstance(description, str) or not 1 <= len(name.strip()) <= 80
            or len(description.strip()) > 400):
        raise WorkflowError("invalid_metadata", "流程名称需要 1–80 字符，说明最多 400 字符。")
    return name.strip(), description.strip()


def _encode(payload: dict) -> str:
    body = canonical_json(payload)
    if len(body) > MAX_RUN_BYTES:
        raise WorkflowError("run_size", "本次证据超过单次本地保存上限，未保存完整结果。")
    return body


class WorkflowStore:
    def __init__(self, workspace: WorkspaceStore):
        self.workspace = workspace

    def workflows(self) -> list[WorkflowInfo]:
        if not self.workspace.path.exists():
            return []
        with closing(self.workspace._connect()) as db:
            rows = db.execute("SELECT * FROM workflows ORDER BY updated_at DESC, workflow_id")
            return [WorkflowInfo(*row) for row in rows]

    def versions(self, workflow_id: str) -> list[int]:
        with closing(self.workspace._connect()) as db:
            return [row[0] for row in db.execute(
                "SELECT version FROM workflow_versions WHERE workflow_id=? ORDER BY version DESC", (workflow_id,))]

    def version(self, workflow_id: str, version: int) -> Version:
        with closing(self.workspace._connect()) as db:
            row = db.execute("""SELECT definition_json, source_run_id, created_at FROM workflow_versions
                                WHERE workflow_id=? AND version=?""", (workflow_id, version)).fetchone()
        if row is None:
            raise WorkflowError("version_not_found", "找不到所选流程版本。")
        body, source, created = row
        return Version(workflow_id, version, Definition.read(body), source, created)

    def create(self, name: str, description: str, definition: Definition, *, origin: tuple[str, dict] | None = None) -> str:
        name, description = _metadata(name, description)
        definition = checked_definition(definition)
        workflow_id, now = uuid4().hex, _now()
        source = uuid4().hex if origin else None
        with closing(self.workspace._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT count(*) FROM workflows").fetchone()[0] >= MAX_WORKFLOWS:
                raise WorkflowError("workflow_limit", "已达本机流程数量上限。")
            if origin and db.execute("SELECT count(*) FROM workflow_runs").fetchone()[0] >= MAX_RUNS:
                raise WorkflowError("history_limit", "已达运行记录上限，请先删除无需保留的流程或历史。")
            db.execute("INSERT INTO workflows VALUES (?, ?, ?, ?, ?)", (workflow_id, name, description, now, now))
            db.execute("INSERT INTO workflow_versions VALUES (?, 1, ?, ?, ?)",
                       (workflow_id, definition.serialize(), source, now))
            if origin:
                dataset_id, payload = origin
                status = "empty" if payload["empty"] else "completed"
                db.execute("""INSERT INTO workflow_runs VALUES (?, ?, 1, ?, ?, ?, 'analysis', ?, ?, ?, ?)""",
                           (source, workflow_id, source, payload["output_digest"], dataset_id, status, now, now,
                            _encode(payload)))
        return workflow_id

    def update_metadata(self, workflow_id: str, name: str, description: str) -> None:
        name, description = _metadata(name, description)
        with closing(self.workspace._connect()) as db, db:
            changed = db.execute("UPDATE workflows SET name=?, description=?, updated_at=? WHERE workflow_id=?",
                                 (name, description, _now(), workflow_id))
            if changed.rowcount != 1:
                raise WorkflowError("workflow_not_found", "该流程已不存在。")

    def add_version(self, based_on: Version, definition: Definition) -> int:
        definition = checked_definition(definition)
        if based_on.definition.serialize() == definition.serialize():
            raise WorkflowError("no_changes", "执行步骤与参数没有变化。")
        with closing(self.workspace._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            latest = db.execute("SELECT max(version) FROM workflow_versions WHERE workflow_id=?",
                                (based_on.workflow_id,)).fetchone()[0]
            if latest != based_on.version:
                raise WorkflowError("version_conflict", "请先选择最新版本，再保存修改。")
            if latest >= MAX_VERSIONS:
                raise WorkflowError("version_limit", "已达单流程版本上限。")
            now, number = _now(), latest + 1
            db.execute("INSERT INTO workflow_versions VALUES (?, ?, ?, NULL, ?)",
                       (based_on.workflow_id, number, definition.serialize(), now))
            db.execute("UPDATE workflows SET updated_at=? WHERE workflow_id=?", (now, based_on.workflow_id))
        return number

    def copy(self, workflow_id: str, version: int, name: str) -> str:
        selected = self.version(workflow_id, version)
        info = next((item for item in self.workflows() if item.workflow_id == workflow_id), None)
        if info is None:
            raise WorkflowError("workflow_not_found", "该流程已不存在。")
        return self.create(name, info.description, selected.definition)

    def delete(self, workflow_id: str) -> None:
        self._recover_interrupted()
        with closing(self.workspace._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM workflow_runs WHERE workflow_id=? AND status='running' LIMIT 1",
                          (workflow_id,)).fetchone():
                raise WorkflowError("workflow_running", "请等待当前运行结束，或在中断记录恢复后删除。")
            db.execute("DELETE FROM workflows WHERE workflow_id=?", (workflow_id,))

    def runs(self, workflow_id: str) -> list[RunEntry]:
        self._recover_interrupted()
        with closing(self.workspace._connect()) as db:
            return [RunEntry(*row) for row in db.execute(
                f"SELECT {_RUN_COLUMNS} FROM workflow_runs WHERE workflow_id=? ORDER BY created_at DESC, run_id",
                (workflow_id,))]

    def run(self, run_id: str) -> RunRecord:
        with closing(self.workspace._connect()) as db:
            row = db.execute(f"SELECT {_RUN_COLUMNS}, payload_json FROM workflow_runs WHERE run_id=?",
                             (run_id,)).fetchone()
        if row is None:
            raise WorkflowError("run_not_found", "找不到本机运行记录。")
        return RunRecord(RunEntry(*row[:-1]), json.loads(row[-1]))

    def _recover_interrupted(self) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="milliseconds")
        error = canonical_json({"code": "interrupted", "message": "运行未在本地完成，请重新预检后提交。"})
        with closing(self.workspace._connect()) as db, db:
            db.execute("""UPDATE workflow_runs SET status='failed', finished_at=?,
                          payload_json=json_set(payload_json, '$.error', json(?))
                          WHERE status='running' AND created_at < ?""", (_now(), error, cutoff))

    def reserve(self, version: Version, dataset_id: str, request_id: str, fingerprint: str, snapshot: dict) -> tuple[str, bool]:
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 96:
            raise WorkflowError("invalid_request_id", "运行请求标识无效。")
        with closing(self.workspace._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT run_id, request_digest FROM workflow_runs WHERE request_id=?",
                               (request_id,)).fetchone()
            if prior is not None:
                if prior[1] != fingerprint:
                    raise WorkflowError("request_conflict", "同一提交标识已绑定其他输入。请重新预检。")
                return prior[0], False
            if db.execute("SELECT count(*) FROM workflow_runs").fetchone()[0] >= MAX_RUNS:
                raise WorkflowError("history_limit", "已达本机运行记录上限，请先删除无需保留的流程。")
            row = db.execute("SELECT definition_json FROM workflow_versions WHERE workflow_id=? AND version=?",
                             (version.workflow_id, version.version)).fetchone()
            if row is None or row[0] != version.definition.serialize():
                raise WorkflowError("version_not_found", "流程版本已不存在或定义不一致。")
            run_id = uuid4().hex
            db.execute("""INSERT INTO workflow_runs VALUES (?, ?, ?, ?, ?, ?, 'replay', 'running', ?, NULL, ?)""",
                       (run_id, version.workflow_id, version.version, request_id, fingerprint, dataset_id,
                        _now(), _encode(snapshot)))
        return run_id, True

    def finish(self, run_id: str, status: str, payload: dict) -> RunRecord:
        try:
            encoded = _encode(payload)
        except WorkflowError as error:
            status = "failed"
            encoded = _encode({"schema_version": 1, "error": {"code": error.code, "message": str(error)},
                               "input": payload.get("input"), "steps": [], "model_requests": 0})
        with closing(self.workspace._connect()) as db, db:
            db.execute("""UPDATE workflow_runs SET status=?, finished_at=?, payload_json=?
                          WHERE run_id=? AND status='running'""", (status, _now(), encoded, run_id))
        return self.run(run_id)
